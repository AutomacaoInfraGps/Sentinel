"""Read native firmware inventory only; no device association, jobs or update decisions."""

from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
from time import monotonic

from scripts.database.capture_switch_firmware_catalog import COLUMNS
from scripts.database.import_switch_firmware_catalog import SOURCE, SOURCE_COLUMNS, ROW_COLUMNS, build_catalog
from scripts.database.sync_switch_firmware_catalog import MARKER_COLUMNS
from services.operational_switch_firmware import POLL_SECONDS
from services.operational_postgres import _identity

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-switch-firmware-read.json'
STATUS_PATH = ROOT / 'output/switch_firmware_postgres_read_status.json'
READ_SURFACES = ('switches', 'edicao_switch', 'preflight_switch')
FAILURE_CODES = frozenset({'contexto_nao_autorizado', 'conteudo_divergente', 'sincronizacao_expirada', 'falha_na_leitura'})
FALLBACK_REASONS = frozenset({'snapshot_indisponivel', 'identidade_nao_confirmada', 'conteudo_divergente'})
REFRESH_SECONDS = 5
SNAPSHOT_TTL_SECONDS = 10
SYNC_TTL_SECONDS = 2 * POLL_SECONDS + 60
_snapshot = None
_loaded_at = None
_lock = threading.Lock()
_startup_lock = threading.Lock()
_worker = None
_surfaces = {}
_started_at = datetime.now(timezone.utc).isoformat()


class FirmwareReadError(ValueError):
    def __init__(self, code):
        self.code = code if code in FAILURE_CODES else 'falha_na_leitura'
        super().__init__('Inventario SQL nao confirmado; fonte local preservada.')


def _now():
    return datetime.now(timezone.utc)


def allowed_runtime():
    return (os.environ.get('COMPUTERNAME', '').upper() == 'RIGEL'
            and os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() == 'production')


def enabled():
    if not allowed_runtime():
        return False
    try:
        value = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'))
        return isinstance(value, dict) and value.get('enabled') is True
    except (OSError, ValueError):
        return False


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def prepare_snapshot(initial, marker, rows, now):
    if (not _aware(now) or initial is None or len(initial) != 6 or initial[0] != SOURCE
            or type(initial[1]) is not int or initial[1] != 1 or not _aware(initial[2])
            or initial[2] > now or marker is None or len(marker) != 5 or not _aware(marker[0])
            or not initial[2] <= marker[0] <= now or type(marker[4]) is not int or marker[4] <= 0):
        raise FirmwareReadError('conteudo_divergente')
    if (now - marker[0]).total_seconds() > SYNC_TTL_SECONDS:
        raise FirmwareReadError('sincronizacao_expirada')
    active, seen = [], set()
    for row in rows:
        if (len(row) != 13 or type(row[-1]) is not bool or not isinstance(row[1], str)
                or row[1].casefold() in seen):
            raise FirmwareReadError('conteudo_divergente')
        seen.add(row[1].casefold())
        if row[-1]:
            if (type(row[0]) is not int or not _aware(row[8]) or row[8] > marker[0]
                    or row[11] is not False):
                raise FirmwareReadError('conteudo_divergente')
            active.append(tuple(row[:-1]))
    active.sort(key=lambda row: row[1])
    if len(active) != marker[4] or [row[0] for row in active] != list(range(1, len(active) + 1)):
        raise FirmwareReadError('conteudo_divergente')
    records = [dict(zip(COLUMNS, (row[1], row[2], row[3], row[4], row[5], row[6], row[7], row[9])))
               | {'diagnostico_vinculo': row[10]} for row in active]
    payload = {'version': 1, 'fonte': SOURCE, 'capturado_em': marker[0].astimezone(timezone.utc).isoformat(),
               'sha256_inventario_projetado': marker[2], 'sha256_cache_status': marker[3],
               'digest_carga': marker[1], 'registros': records}
    try:
        catalog = build_catalog(json.dumps(payload, ensure_ascii=True).encode())
    except Exception:
        raise FirmwareReadError('conteudo_divergente') from None
    if catalog.rows != tuple(active):
        raise FirmwareReadError('conteudo_divergente')
    return catalog


def fetch_snapshot():
    if not allowed_runtime():
        raise FirmwareReadError('contexto_nao_autorizado')
    try:
        from services.operational_postgres import connect_collector
        with connect_collector(read_only=True) as connection:
            with connection.cursor() as cursor:
                cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                cursor.execute("SET LOCAL statement_timeout='5s'")
                _identity(cursor)
                cursor.execute('SELECT ' + SOURCE_COLUMNS + ' FROM operacional.fontes_firmware_switches WHERE id=%s', (SOURCE,))
                initial = cursor.fetchone()
                cursor.execute('SELECT ' + MARKER_COLUMNS + ' FROM operacional.sincronizacoes_firmware_switches WHERE fonte_id=%s', (SOURCE,))
                marker = cursor.fetchone()
                cursor.execute('SELECT ' + ROW_COLUMNS + ',presente_na_captura FROM operacional.inventario_firmware_switches WHERE fonte_id=%s', (SOURCE,))
                rows = cursor.fetchall()
        return prepare_snapshot(initial, marker, rows, _now())
    except FirmwareReadError:
        raise
    except Exception:
        raise FirmwareReadError('falha_na_leitura') from None


def read_audit_snapshot():
    with _lock:
        return {'desde_inicio_processo_em_utc': _started_at, 'por_superficie': deepcopy(_surfaces),
                'escopo': 'somente_inventario_firmware_nativo', 'contagens_sao_projecoes_nao_switches_unicos': True}


def _publish_status(mode, diagnostic):
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=STATUS_PATH.parent, prefix='.switch-firmware-read-', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump({'modo': mode, 'consultado_em_utc': _now().isoformat(),
                       'diagnostico': diagnostic if diagnostic in FAILURE_CODES else None,
                       'leituras_observadas': read_audit_snapshot()}, stream, allow_nan=False)
        os.replace(temporary, STATUS_PATH)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def refresh(logger=None):
    global _snapshot, _loaded_at
    snapshot, diagnostic = None, None
    if enabled():
        try:
            snapshot = fetch_snapshot()
            if not enabled():
                snapshot = None
        except Exception as exc:
            diagnostic = exc.code if isinstance(exc, FirmwareReadError) else 'falha_na_leitura'
    with _lock:
        _snapshot, _loaded_at = snapshot, monotonic() if snapshot is not None else None
    if allowed_runtime() and (snapshot is not None or diagnostic or STATUS_PATH.exists()):
        try:
            _publish_status('leitura_preparada' if snapshot is not None else
                            'indisponivel' if diagnostic else 'desabilitado', diagnostic)
        except Exception:
            if logger:
                logger.warning('Telemetria de firmware SQL indisponivel; fonte local preservada.')
    return snapshot is not None


def project_records(records, *, audit_surface):
    if audit_surface not in READ_SURFACES:
        raise ValueError('Superficie de firmware desconhecida.')
    from services import switch_firmware_inventory_storage
    if switch_firmware_inventory_storage.enabled():
        return switch_firmware_inventory_storage.project(records)
    result = deepcopy(records)
    active = enabled()
    with _lock:
        age = monotonic() - _loaded_at if _loaded_at is not None else None
        catalog = _snapshot if active and age is not None and 0 <= age <= SNAPSHOT_TTL_SECONDS else None
    expected = {} if catalog is None else {
        row[1]: dict(zip(COLUMNS, (row[1], row[2], row[3], row[4], row[5], row[6], row[7], row[9])))
        for row in catalog.rows}
    counts = Counter(str(item.get('host')).casefold() for item in result if isinstance(item, dict))
    for item in result:
        reason = None
        key = item.get('host') if isinstance(item, dict) else None
        if catalog is None:
            reason = 'snapshot_indisponivel'
        elif not isinstance(key, str) or key not in expected or counts[key.casefold()] != 1:
            reason = 'identidade_nao_confirmada'
        elif any(item.get(field) != expected[key][field] for field in COLUMNS):
            reason = 'conteudo_divergente'
        if reason is None:
            item.update(expected[key])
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
    from services import switch_firmware_inventory_storage
    if switch_firmware_inventory_storage.enabled():
        return None
    with _startup_lock:
        if _worker is not None and _worker.is_alive():
            return _worker

        def run():
            while True:
                refresh(logger)
                threading.Event().wait(REFRESH_SECONDS)

        _worker = threading.Thread(target=run, name='switch-firmware-sql-reader', daemon=True)
        _worker.start()
        return _worker
