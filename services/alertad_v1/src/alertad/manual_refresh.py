"""Pedido web persistido; apenas o worker consulta o diretório, sem entregas."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from uuid import uuid4


REQUEST_KEY = 'password_expiry:manual_refresh:v1'
WORKER_KEY = 'password_expiry:manual_refresh:worker:v1'


def read(connection, key):
    row = connection.execute('SELECT value FROM runtime_metadata WHERE key=?', (key,)).fetchone()
    return json.loads(row['value']) if row else None


def write(connection, key, value):
    connection.execute('''INSERT INTO runtime_metadata(key,value) VALUES (?,?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value''', (key, json.dumps(value)))


@contextmanager
def _connect(database_path, *, writable=False):
    from .sentinel_read import SentinelAlertReader
    # Reutiliza a validação de caminho local/arquivo/esquema, sem criar ou migrar banco.
    reader = SentinelAlertReader(database_path)
    with closing(reader._connect()) as validated:
        validated.execute('SELECT 1 FROM runtime_metadata LIMIT 1')
    connection = sqlite3.connect(f'{reader.database_path.as_uri()}?mode={"rw" if writable else "ro"}',
                                 uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    try:
        if writable:
            connection.execute('BEGIN IMMEDIATE')
        yield connection
        if writable:
            connection.commit()
    finally:
        connection.close()


def request_refresh(database_path, *, now=None, connection_factory=None):
    now = now or datetime.now(timezone.utc)
    scope = connection_factory(writable=True) if connection_factory else _connect(database_path, writable=True)
    with scope as connection:
        worker = read(connection, WORKER_KEY)
        if not worker or now - datetime.fromisoformat(worker['at']) > timedelta(minutes=5):
            raise RuntimeError('Worker de validade sem confirmação recente; confira se a rotina está habilitada.')
        previous = read(connection, REQUEST_KEY)
        if previous:
            created = datetime.fromisoformat(previous['created_at'])
            # Cliques simultâneos/seguidos compartilham o mesmo pedido, inclusive entre usuários.
            if ((previous['status'] in {'pending', 'running'} and now-created < timedelta(minutes=15))
                    or now-created < timedelta(seconds=30)):
                return dict(previous, reused=True)
        item = {'id': uuid4().hex, 'status': 'pending', 'created_at': now.isoformat()}
        write(connection, REQUEST_KEY, item)
        return item


def refresh_status(database_path, request_id, *, now=None, connection_factory=None):
    now = now or datetime.now(timezone.utc)
    scope = connection_factory(writable=False) if connection_factory else _connect(database_path)
    with scope as connection:
        item = read(connection, REQUEST_KEY)
    if not item or item['id'] != request_id:
        raise LookupError('Pedido de atualização não encontrado ou substituído.')
    if item['status'] in {'pending', 'running'} and now-datetime.fromisoformat(item['created_at']) >= timedelta(minutes=15):
        return dict(item, status='expired')
    return item


def claim_refresh(store, now):
    with store._connection(immediate=True) as connection:
        write(connection, WORKER_KEY, {'at': now.isoformat()})
        item = read(connection, REQUEST_KEY)
        if not item or item['status'] not in {'pending', 'running'}:
            return None
        if now-datetime.fromisoformat(item['created_at']) >= timedelta(minutes=15):
            item['status'] = 'expired'
            write(connection, REQUEST_KEY, item)
            return None
        if item['status'] == 'running' and now < datetime.fromisoformat(item['lease_until']):
            return None
        item.update(status='running', lease_until=(now+timedelta(minutes=5)).isoformat())
        write(connection, REQUEST_KEY, item)
        return item


def finish_refresh(store, item, now, *, checked, failed):
    with store._connection(immediate=True) as connection:
        current = read(connection, REQUEST_KEY)
        if current and current['id'] == item['id'] and current.get('lease_until') == item['lease_until']:
            current.update(status='partial' if failed else 'done', checked=checked, failed=failed,
                           finished_at=now.isoformat())
            write(connection, REQUEST_KEY, current)
