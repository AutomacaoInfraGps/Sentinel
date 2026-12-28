"""Explicit PostgreSQL selection shared by embedded V1 worker and web readers."""
from contextlib import contextmanager
import json
import ntpath
import os
from pathlib import Path
import re
import stat

from services.alertad_v1_sql_core import IsolatedV1Core, CoreError
from services.alertad_v1_sql_worker import IsolatedWorkerStore, refresh as sql_refresh
from services.alertad_v1_sql_reader import IsolatedV1Reader

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/alertad-v1-storage.json'
REQUIRED_PATH = ROOT / 'instance/alertad-v1-sql-only.json'
DATABASE = 'sentinel'


def origin(path):
    value = str(path)
    if (not re.match(r'^[A-Za-z]:[\\/]', value) or
            any(char in value for char in ('$', '%', '\x00', '\r', '\n'))):
        raise CoreError('origem_invalida')
    return ntpath.normcase(ntpath.normpath(value))


def _guard(path):
    for part in (Path(path), *Path(path).parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise CoreError('configuracao_redirecionada')


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CoreError('configuracao_duplicada')
        result[key] = value
    return result


def _flag(path):
    _guard(path)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 8192:
        raise CoreError('configuracao_invalida')
    with path.open('rb') as handle:
        raw = handle.read(8193)
    if len(raw) > 8192:
        raise CoreError('configuracao_invalida')
    return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique)


def selection():
    try:
        if not os.path.lexists(CONFIG_PATH) and not os.path.lexists(REQUIRED_PATH):
            return None
        config, required = _flag(CONFIG_PATH), _flag(REQUIRED_PATH)
        if (type(config) is not dict or set(config) != {'backend', 'origin'} or
                config['backend'] != 'postgresql' or type(config['origin']) is not str or
                type(required) is not dict or set(required) != {'version'} or
                type(required['version']) is not int or required['version'] != 1 or
                os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL' or
                os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise CoreError('configuracao_divergente')
        return origin(config['origin'])
    except CoreError:
        raise
    except (OSError, ValueError, TypeError, RecursionError):
        raise CoreError('configuracao_indisponivel') from None


def require_source(path):
    selected = selection()
    if selected is None or selected != origin(path):
        raise CoreError('origem_divergente')
    return selected


def _connect(*, read_only):
    from scripts.database.postgresql_backup import runtime_guard
    from services.operational_postgres_credentials import read_collector_password
    import psycopg
    runtime_guard()
    return psycopg.connect(host='127.0.0.1', port=5433, dbname=DATABASE,
        user='sentinel_collector', password=read_collector_password(), connect_timeout=5,
        autocommit=False, options='-c search_path=pg_catalog -c timezone=UTC' +
        (' -c default_transaction_read_only=on' if read_only else ''))


class SelectionScope:
    @classmethod
    def _allowed_database(cls, database):
        # No caller-supplied routing. Native rehearsal replaces this module constant
        # in its own process, never through environment/config/HTTP parameters.
        return database == DATABASE

    def __init__(self, database, *, source, **kwargs):
        self.source = require_source(source)
        self.database_path = Path(source)  # Protect legacy file/aliases during CSV export.
        if kwargs.get('database_mode', 'production') != 'production':
            raise CoreError('modo_divergente')
        super().__init__(database, **kwargs)

    @contextmanager
    def _connection(self, *, immediate=False):
        if require_source(self.source) != self.source:
            raise CoreError('origem_divergente')
        with super()._connection(immediate=immediate) as connection:
            with connection.db.cursor() as cursor:
                cursor.execute('SELECT source_path FROM operacional.alertad_v1_cutover WHERE id=1')
                if cursor.fetchone() != (self.source,):
                    raise CoreError('proveniencia_divergente')
            yield connection


class SelectedCore(SelectionScope, IsolatedV1Core):
    pass


class SelectedWorker(SelectionScope, IsolatedWorkerStore):
    def record_collection_status(self, succeeded):
        from datetime import datetime, timezone
        from services.alertad_v1.src.alertad.manual_refresh import write
        if type(succeeded) is not bool or self._lease is None or self._lease.token is None:
            raise CoreError('worker_lock_ausente')
        with self._connection(immediate=True) as connection:
            write(connection, 'alertad:worker:collection:v1', {
                'at':datetime.now(timezone.utc).isoformat(), 'ok':succeeded,
                'epoch':self._lease.token[0],
            })


def store(path, *, worker=False, **kwargs):
    require_source(path)
    return (SelectedWorker if worker else SelectedCore)(DATABASE, source=path,
        connection_factory=_connect, **kwargs)


def reader(path):
    if selection() is None:
        from services.alertad_v1.src.alertad.sentinel_read import SentinelAlertReader
        return SentinelAlertReader(path)
    return IsolatedV1Reader(store(path))


def refresh(path, *, request_id=None, now=None):
    if selection() is None:
        from services.alertad_v1.src.alertad.manual_refresh import request_refresh, refresh_status
        return (refresh_status(path, request_id, now=now) if request_id is not None
                else request_refresh(path, now=now))
    return sql_refresh(store(path), request_id=request_id, now=now)
