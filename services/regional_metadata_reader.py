"""Optional descriptive metadata reader. No identity, scope, device or SLA changes."""

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile
import threading
from time import monotonic

from scripts.database.import_regional_metadata_catalog import SOURCE, SOURCE_COLUMNS, ROW_COLUMNS, FIELDS, build_catalog
from scripts.database.sync_regional_metadata_catalog import MARKER_COLUMNS
from services.operational_regional_metadata import POLL_SECONDS
from services.operational_postgres import _identity

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-regional-metadata-read.json'
STATUS_PATH = ROOT / 'output/regional_metadata_postgres_read_status.json'
READ_SURFACES = ('regionais', 'detalhe_regional', 'mapa', 'fluxo_neural', 'exportacao_fluxo_neural')
METADATA_FIELDS = FIELDS[1:]
FAILURE_CODES = frozenset({'contexto_nao_autorizado', 'conteudo_divergente', 'sincronizacao_expirada', 'falha_na_leitura'})
FALLBACK_REASONS = frozenset({'snapshot_indisponivel', 'identidade_nao_confirmada', 'metadados_divergentes'})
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


class MetadataReadError(ValueError):
    def __init__(self, code):
        self.code = code if code in FAILURE_CODES else 'falha_na_leitura'
        super().__init__('Metadados SQL nao confirmados; cadastro local preservado.')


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


def prepare_snapshot(initial, marker, rows, parents, now):
    if (not _aware(now) or initial is None or len(initial) != 7 or initial[0] != SOURCE
            or type(initial[1]) is not int or initial[1] != 1 or not _aware(initial[2])
            or initial[2] > now or any(not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value)
                                       for value in initial[4:7])
            or marker is None or len(marker) != 6 or not _aware(marker[0])
            or not initial[2] <= marker[0] <= now or type(marker[5]) is not int or marker[5] <= 0):
        raise MetadataReadError('conteudo_divergente')
    if (now - marker[0]).total_seconds() > SYNC_TTL_SECONDS:
        raise MetadataReadError('sincronizacao_expirada')
    active, seen = [], set()
    for row in rows:
        if len(row) != 6 or type(row[-1]) is not bool or not isinstance(row[0], str) or row[0] in seen:
            raise MetadataReadError('conteudo_divergente')
        seen.add(row[0])
        if row[-1]:
            active.append(tuple(row[:-1]))
    if len(active) != marker[5]:
        raise MetadataReadError('conteudo_divergente')
    payload = {'version': 1, 'fonte': SOURCE, 'capturado_em': marker[0].astimezone(timezone.utc).isoformat(),
               'publicacao_textual': marker[1], 'sha256_arquivo_origem': marker[2],
               'sha256_metadados': marker[3], 'digest_carga': marker[4],
               'regionais': [dict(zip(FIELDS, row)) for row in sorted(active)]}
    try:
        catalog = build_catalog(json.dumps(payload, ensure_ascii=True).encode())
    except Exception:
        raise MetadataReadError('conteudo_divergente') from None
    parent_index = {}
    for row in parents:
        if (len(row) != 3 or not isinstance(row[0], str) or row[0] in parent_index
                or not isinstance(row[1], str) or type(row[2]) is not bool):
            raise MetadataReadError('conteudo_divergente')
        parent_index[row[0]] = tuple(row[1:])
    if any(parent_index.get(row[0]) != (row[1], True) for row in catalog.rows):
        raise MetadataReadError('conteudo_divergente')
    return catalog


def fetch_snapshot():
    if not allowed_runtime():
        raise MetadataReadError('contexto_nao_autorizado')
    try:
        from services.operational_postgres import connect_collector
        with connect_collector(read_only=True) as connection:
            with connection.cursor() as cursor:
                cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                cursor.execute("SET LOCAL statement_timeout='5s'")
                _identity(cursor)
                cursor.execute('SELECT ' + SOURCE_COLUMNS + ' FROM operacional.fontes_metadados_regionais WHERE id=%s', (SOURCE,))
                initial = cursor.fetchone()
                cursor.execute('SELECT ' + MARKER_COLUMNS + ' FROM operacional.sincronizacoes_metadados_regionais WHERE fonte_id=%s', (SOURCE,))
                marker = cursor.fetchone()
                cursor.execute('SELECT ' + ROW_COLUMNS + ',presente_na_captura FROM operacional.metadados_regionais WHERE fonte_id=%s', (SOURCE,))
                rows = cursor.fetchall()
                cursor.execute('SELECT codigo,nome,presente_no_cadastro FROM operacional.regionais')
                parents = cursor.fetchall()
        return prepare_snapshot(initial, marker, rows, parents, _now())
    except MetadataReadError:
        raise
    except Exception:
        raise MetadataReadError('falha_na_leitura') from None


def read_audit_snapshot():
    with _lock:
        return {'desde_inicio_processo_em_utc': _started_at, 'por_superficie': deepcopy(_surfaces),
                'escopo': 'somente_metadados_descritivos_regionais', 'contagens_sao_projecoes_nao_regionais_unicas': True}


def _publish_status(mode, diagnostic):
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=STATUS_PATH.parent, prefix='.regional-metadata-read-', suffix='.tmp')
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
            diagnostic = exc.code if isinstance(exc, MetadataReadError) else 'falha_na_leitura'
    with _lock:
        _snapshot, _loaded_at = snapshot, monotonic() if snapshot is not None else None
    if allowed_runtime() and (snapshot is not None or diagnostic or STATUS_PATH.exists()):
        try:
            _publish_status('leitura_preparada' if snapshot is not None else
                            'indisponivel' if diagnostic else 'desabilitado', diagnostic)
        except Exception:
            if logger:
                logger.warning('Telemetria de metadados SQL indisponivel; cadastro local preservado.')
    return snapshot is not None


def _display_enabled():
    from services.http_read_snapshot import read_once
    source = (CONFIG_PATH, os.environ.get('COMPUTERNAME'), os.environ.get('SENTINEL_RUNTIME_MODE'))
    return read_once('_regional_metadata_display_mode', source, enabled)


def project_record(record, *, regional=None, audit_surface):
    if audit_surface not in READ_SURFACES:
        raise ValueError('Superficie de metadados desconhecida.')
    result = dict(record)
    reason, expected = None, None
    active = _display_enabled()
    with _lock:
        age = monotonic() - _loaded_at if _loaded_at is not None else None
        catalog = _snapshot if active and age is not None and 0 <= age <= SNAPSHOT_TTL_SECONDS else None
        if catalog is not None:
            code = regional if regional is not None else result.get('codigo')
            if (isinstance(code, str) and code == code.strip().upper()
                    and all(result.get(field, code) == code for field in ('codigo', 'codigo_regional'))):
                expected = next((dict(zip(METADATA_FIELDS, row[1:])) for row in catalog.rows if row[0] == code), None)
    if catalog is None:
        reason = 'snapshot_indisponivel'
    elif expected is None:
        reason = 'identidade_nao_confirmada'
    elif (not any(field in result for field in METADATA_FIELDS)
          or any(result[field] != expected[field] for field in METADATA_FIELDS if field in result)):
        reason = 'metadados_divergentes'
    if reason is None:
        for field in METADATA_FIELDS:
            if field in result:
                result[field] = expected[field]
    if active:
        with _lock:
            item = _surfaces.setdefault(audit_surface, {'fontes': {'postgresql': 0, 'cache_local': 0},
                                                      'fallbacks_por_motivo': {}, 'ultima_projecao_em_utc': None})
            item['fontes']['postgresql' if reason is None else 'cache_local'] += 1
            if reason:
                item['fallbacks_por_motivo'][reason] = item['fallbacks_por_motivo'].get(reason, 0) + 1
            item['ultima_projecao_em_utc'] = _now().isoformat()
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

        _worker = threading.Thread(target=run, name='regional-metadata-sql-reader', daemon=True)
        _worker.start()
        return _worker
