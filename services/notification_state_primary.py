"""Opt-in SQL-only notification marks. No file cache, offline queue or replay."""

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path

from scripts.database.import_notification_state_catalog import build_notification_state_catalog
from services import operational_notification_state as shadow

CONFIG_PATH = Path(__file__).resolve().parents[1] / 'instance/notification-state-storage.json'
REQUIRED_PATH = CONFIG_PATH.with_name('notification-state-sql-only.json')


class NotificationStateUnavailable(RuntimeError):
    def __init__(self):
        super().__init__('Estado do sino indisponivel. Nenhuma acao foi confirmada; tente novamente.')


def enabled():
    """Missing config preserves pre-migration behavior; invalid config fails closed."""
    required = REQUIRED_PATH.exists()
    try:
        if required and json.loads(REQUIRED_PATH.read_text(encoding='utf-8-sig')) != {'version': 1}:
            raise NotificationStateUnavailable()
        settings = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        if required:
            raise NotificationStateUnavailable() from None
        return False
    except (OSError, ValueError):
        raise NotificationStateUnavailable() from None
    if not isinstance(settings, dict) or set(settings) != {'backend'} or settings['backend'] not in ('legacy', 'postgresql'):
        raise NotificationStateUnavailable()
    if settings['backend'] == 'postgresql':
        if not required or not shadow.allowed_runtime():
            raise NotificationStateUnavailable()
        return True
    if required:
        raise NotificationStateUnavailable()
    return False


def _validate(username, state):
    if not isinstance(username, str):
        raise NotificationStateUnavailable()
    build_notification_state_catalog(json.dumps({'users': {username: state}}, ensure_ascii=True).encode())
    return deepcopy(state)


def apply_action(state, kind, ids, occurred_at):
    fields = {'seen': ('seen_ids', 'viewed_at'), 'dismiss': ('dismissed_ids', 'cleared_at')}
    if kind not in fields or not isinstance(ids, list) or len(ids) > 500:
        raise NotificationStateUnavailable()
    list_field, date_field = fields[kind]
    # Validate incoming IDs independently, then reproduce the native ordering/cap.
    unique = list(dict.fromkeys(ids))
    _validate('validation', {list_field: unique, date_field: occurred_at})
    result = deepcopy(state)
    result[list_field] = list(dict.fromkeys(result.get(list_field, []) + unique))[-2000:]
    result[date_field] = occurred_at
    return result


def _require_activation(cursor):
    cursor.execute('SELECT digest_inicial FROM operacional.estado_sino_migracao WHERE id=1')
    row = cursor.fetchone()
    if row is None:
        raise NotificationStateUnavailable()
    shadow._hash(row[0])


def _transaction(connection, username, *, kind=None, ids=None):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED' if kind else
                       'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL lock_timeout='2s'")
        cursor.execute("SET LOCAL statement_timeout='5s'")
        shadow._identity(cursor)
        _require_activation(cursor)
        if kind:
            # Locks only this user and creates new users atomically; concurrent writers
            # cannot both start from an empty or stale projection.
            cursor.execute('INSERT INTO operacional.estado_sino_usuarios (usuario,estado) VALUES (%s,%s::jsonb) '
                           'ON CONFLICT(usuario) DO NOTHING', (username, '{}'))
        cursor.execute('SELECT estado FROM operacional.estado_sino_usuarios WHERE usuario=%s' +
                       (' FOR UPDATE' if kind else ''), (username,))
        row = cursor.fetchone()
        state = _validate(username, row[0] if row else {})
        if kind:
            state = apply_action(state, kind, ids, datetime.now(timezone.utc).isoformat())
            _validate(username, state)
            cursor.execute('UPDATE operacional.estado_sino_usuarios SET estado=%s::jsonb, '
                           'atualizado_em=CURRENT_TIMESTAMP WHERE usuario=%s',
                           (json.dumps(state, ensure_ascii=True), username))
        return state


def user_state(username):
    try:
        if not enabled():
            raise NotificationStateUnavailable()
        _validate(username, {})
        from services.operational_postgres import connect_collector
        with connect_collector(read_only=True) as connection:
            return _transaction(connection, username)
    except Exception:
        raise NotificationStateUnavailable() from None


def record(username, kind, ids):
    try:
        if not enabled():
            raise NotificationStateUnavailable()
        if kind not in ('seen', 'dismiss') or not isinstance(ids, list) or len(ids) > 500:
            raise NotificationStateUnavailable()
        _validate(username, {})
        from services.operational_postgres import connect_collector
        with connect_collector() as connection:
            result = _transaction(connection, username, kind=kind, ids=ids)
        # Connection context commits before a successful result can leave this function.
        return result
    except Exception:
        raise NotificationStateUnavailable() from None
