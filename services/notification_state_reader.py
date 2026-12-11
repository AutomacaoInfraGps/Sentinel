"""Optional per-user read-state projection; native JSON writes remain authoritative."""

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
from time import monotonic

from scripts.database.import_notification_state_catalog import build_notification_state_catalog
from services import operational_notification_state as sync

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-notification-state-read.json'
STATUS_PATH = ROOT / 'output/notification_state_postgres_read_status.json'
READ_SURFACES = ('sino_usuario',)
FAILURE_CODES = frozenset({'contexto_nao_autorizado', 'conteudo_divergente', 'marcador_divergente',
                           'sincronizacao_expirada', 'falha_na_leitura'})
FALLBACK_REASONS = frozenset({'snapshot_indisponivel', 'identidade_nao_confirmada', 'estado_local_divergente'})
REFRESH_SECONDS = 5
SNAPSHOT_TTL_SECONDS = 10
SYNC_TTL_SECONDS = 2 * sync.POLL_SECONDS + 60
_snapshot = None
_loaded_at = None
_lock = threading.Lock()
_startup_lock = threading.Lock()
_worker = None
_surfaces = {}
_started_at = datetime.now(timezone.utc).isoformat()


class NotificationStateReadError(ValueError):
    def __init__(self, code):
        self.code = code if code in FAILURE_CODES else 'falha_na_leitura'
        super().__init__('Estado SQL do sino nao confirmado; estado local preservado.')


def _now():
    return datetime.now(timezone.utc)


def allowed_runtime():
    return sync.allowed_runtime()


def enabled():
    from services.notification_state_primary import enabled as primary_enabled
    if primary_enabled():
        return False
    if not allowed_runtime():
        return False
    try:
        value = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'))
        return isinstance(value, dict) and value.get('enabled') is True
    except (OSError, ValueError):
        return False


def prepare_snapshot(source, marker, users, marks, initial_digest, now):
    if (not isinstance(now, datetime) or now.utcoffset() is None or marker is None or len(marker) != 3
            or not isinstance(marker[0], datetime) or marker[0].utcoffset() is None or marker[0] > now):
        raise NotificationStateReadError('marcador_divergente')
    if (now - marker[0]).total_seconds() > SYNC_TTL_SECONDS:
        raise NotificationStateReadError('sincronizacao_expirada')
    try:
        states = {}
        for row in users:
            if (len(row) != 7 or not isinstance(row[0], str) or row[0] in states
                    or any(type(row[index]) is not bool for index in (1, 2, 3, 5))):
                raise ValueError()
            state = {}
            for index, field in ((1, 'seen_ids'), (2, 'dismissed_ids')):
                if row[index]:
                    state[field] = []
            for index, field in ((3, 'viewed_at'), (5, 'cleared_at')):
                if row[index]:
                    state[field] = row[index + 1]
                elif row[index + 1] is not None:
                    raise ValueError()
            states[row[0]] = state
        seen = set()
        for row in marks:
            if len(row) != 4 or row[0] not in states or row[1] not in ('vista', 'dispensada'):
                raise ValueError()
            field = 'seen_ids' if row[1] == 'vista' else 'dismissed_ids'
            entries = states[row[0]].get(field)
            if (entries is None or type(row[2]) is not int or row[2] != len(entries) + 1
                    or not isinstance(row[3], str) or (row[0], row[1], row[3]) in seen):
                raise ValueError()
            entries.append(row[3])
            seen.add((row[0], row[1], row[3]))
        catalog = build_notification_state_catalog(json.dumps({'users': states}, ensure_ascii=True).encode())
        if catalog.users != tuple(users) or catalog.marks != tuple(marks):
            raise ValueError()
        expected = sync.prepare_snapshot(catalog, sync.SOURCE_PATH, initial_digest, now)
        sync._validate_database(source, marker, (catalog.users, catalog.marks), expected)
        return states
    except Exception:
        raise NotificationStateReadError('conteudo_divergente') from None


def fetch_snapshot():
    if not allowed_runtime():
        raise NotificationStateReadError('contexto_nao_autorizado')
    try:
        initial_digest = sync._settings().get('initial_digest')
        from services.operational_postgres import connect_collector
        with connect_collector(read_only=True) as connection:
            with connection.cursor() as cursor:
                cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                cursor.execute("SET LOCAL statement_timeout='5s'")
                sync._identity(cursor)
                cursor.execute(sync.SOURCE_SQL, (sync.SOURCE_ID,))
                source = cursor.fetchone()
                cursor.execute(sync.MARKER_SQL, (sync.SOURCE_ID,))
                marker = cursor.fetchone()
                users, marks = sync._read_content(cursor)
        return prepare_snapshot(source, marker, users, marks, initial_digest, _now())
    except NotificationStateReadError:
        raise
    except Exception:
        raise NotificationStateReadError('falha_na_leitura') from None


def read_audit_snapshot():
    with _lock:
        return {'desde_inicio_processo_em_utc': _started_at, 'por_superficie': deepcopy(_surfaces),
                'contagens_sao_leituras_nao_usuarios_unicos': True}


def _publish_status(mode, diagnostic, observed=None):
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=STATUS_PATH.parent, prefix='.notification-state-read-', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump({'modo': mode, 'consultado_em_utc': _now().isoformat(),
                       'diagnostico': diagnostic if diagnostic in FAILURE_CODES else None,
                       'leituras_observadas': read_audit_snapshot() if observed is None else observed}, stream, allow_nan=False)
        os.replace(temporary, STATUS_PATH)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def refresh(logger=None):
    global _snapshot, _loaded_at
    from services import notification_state_primary as primary
    try:
        sql_only = primary.enabled()
    except Exception:
        # A broken cutover configuration must not reactivate the legacy reader.
        sql_only = True
    if sql_only:
        diagnostic = None
        with _lock:
            _snapshot, _loaded_at = None, None
        try:
            primary.check_database()
        except Exception:
            diagnostic = 'falha_na_leitura'
        try:
            _publish_status('persistencia_sql_preparada' if diagnostic is None else 'indisponivel',
                            diagnostic, primary.read_audit_snapshot())
        except Exception:
            if logger:
                logger.warning('Telemetria agregada do backend SQL do sino indisponivel.')
        return diagnostic is None
    snapshot, diagnostic = None, None
    if enabled():
        try:
            snapshot = fetch_snapshot()
            if not enabled():
                snapshot = None
        except Exception as exc:
            diagnostic = exc.code if isinstance(exc, NotificationStateReadError) else 'falha_na_leitura'
    with _lock:
        _snapshot, _loaded_at = snapshot, monotonic() if snapshot is not None else None
    if allowed_runtime() and (snapshot is not None or diagnostic or STATUS_PATH.exists()):
        try:
            _publish_status('leitura_preparada' if snapshot is not None else
                            'indisponivel' if diagnostic else 'desabilitado', diagnostic)
        except Exception:
            if logger:
                logger.warning('Telemetria do estado SQL do sino indisponivel; JSON preservado.')
    return snapshot is not None


def project_user_state(username, local_state, *, audit_surface):
    if audit_surface not in READ_SURFACES:
        raise ValueError('Superficie de estado do sino desconhecida.')
    result = deepcopy(local_state)
    active = enabled()
    with _lock:
        age = monotonic() - _loaded_at if _loaded_at is not None else None
        available = active and age is not None and 0 <= age <= SNAPSHOT_TTL_SECONDS
        # Copy only this exact user's state into the request, not the global snapshot.
        expected = deepcopy(_snapshot.get(username)) if available and _snapshot is not None and isinstance(username, str) else None
        available = available and _snapshot is not None
    reason = None
    if not available:
        reason = 'snapshot_indisponivel'
    elif expected is None:
        reason = 'identidade_nao_confirmada'
    elif not isinstance(local_state, dict) or local_state != expected:
        reason = 'estado_local_divergente'
    else:
        result = expected
    if active:
        with _lock:
            entry = _surfaces.setdefault(audit_surface, {'fontes': {'postgresql': 0, 'cache_local': 0},
                                                        'fallbacks_por_motivo': {}, 'ultima_projecao_em_utc': None})
            entry['fontes']['postgresql' if reason is None else 'cache_local'] += 1
            if reason:
                entry['fallbacks_por_motivo'][reason] = entry['fallbacks_por_motivo'].get(reason, 0) + 1
            entry['ultima_projecao_em_utc'] = _now().isoformat()
    return result


def start_reader(logger=None):
    global _worker
    if not allowed_runtime():
        return None
    with _startup_lock:
        if _worker is not None and _worker.is_alive():
            return _worker

        def run():
            while True:
                refresh(logger)
                threading.Event().wait(REFRESH_SECONDS)

        _worker = threading.Thread(target=run, name='notification-state-sql-reader', daemon=True)
        _worker.start()
        return _worker
