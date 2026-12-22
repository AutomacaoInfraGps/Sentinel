"""Optional server inventory concordance. No observation, credential or collector projection."""

from copy import deepcopy
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import tempfile
import threading
from time import monotonic

from scripts.database.audit_server_postgres import COLUMNS, _index, compare_rows, read_primary_rows, read_rows
from scripts.database.import_firewall_cache import _unique_keys
from scripts.database.import_server_catalog import _text
from services.operational_server_postgres import prepare_server_snapshot
from services.request_timing import timed_stage

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-server-catalog-read.json'
SOURCE_PATH = ROOT / 'estrutura_regionais.json'
STATUS_PATH = ROOT / 'output/server_catalog_postgres_read_status.json'
READ_SURFACES = ('servidores', 'detalhe_regional', 'regionais', 'notificacoes',
                 'mapa', 'fluxo_neural', 'exportacao_fluxo_neural')
FIELDS = ('nome', 'tipo', 'ip', 'modelo', 'funcao', 'sistema_operacional', 'ativo', 'tipo_monitoramento')
FAILURE_CODES = frozenset({'contexto_nao_autorizado', 'publicacao_futura', 'cadastro_divergente', 'falha_na_leitura'})
REFRESH_SECONDS = 5
SNAPSHOT_TTL_SECONDS = 10
_snapshot = None
_loaded_at = None
_lock = threading.Lock()
_startup_lock = threading.Lock()
_worker = None
_surfaces = {}
_started_at = datetime.now(timezone.utc).isoformat()


class CatalogReadError(ValueError):
    def __init__(self, code):
        self.code = code if code in FAILURE_CODES else 'falha_na_leitura'
        super().__init__('Cadastro SQL nao confirmado; fonte local preservada.')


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


def prepare_snapshot(source, regionals, rows, marker, now):
    if not isinstance(now, datetime) or now.utcoffset() is None or source.published_at > now:
        raise CatalogReadError('publicacao_futura')
    if not compare_rows(source, regionals, rows, marker)['cadastro_publicado_confere_com_sql']:
        raise CatalogReadError('cadastro_divergente')
    database = _index([tuple(row[:-1]) for row in rows if row[-1]])
    result = {}
    for row in source.servers:
        stored = dict(zip(COLUMNS, database[(row[0], row[1].casefold())]))
        result[row[:2]] = {field: stored[field] for field in FIELDS}
    return result


def fetch_snapshot():
    if not allowed_runtime():
        raise CatalogReadError('contexto_nao_autorizado')
    try:
        from services import regional_structure_storage as storage
        primary = storage.enabled()
        if primary:
            storage.require_canonical_source(SOURCE_PATH)
        else:
            source = prepare_server_snapshot(json.loads(SOURCE_PATH.read_bytes().decode('utf-8-sig'),
                                                        object_pairs_hook=_unique_keys))
        from services.operational_postgres import connect_collector
        with connect_collector(read_only=True) as connection:
            if primary:
                source, state, _revision = read_primary_rows(connection)
            else:
                state = read_rows(connection)
        if storage.enabled() != primary:
            raise CatalogReadError('falha_na_leitura')
        return prepare_snapshot(source, *state, _now())
    except CatalogReadError:
        raise
    except Exception:
        raise CatalogReadError('falha_na_leitura') from None


def read_audit_snapshot():
    with _lock:
        return {'desde_inicio_processo_em_utc': _started_at, 'por_superficie': deepcopy(_surfaces),
                'escopo': 'somente_cadastro_servidores', 'observacoes_nao_projetadas': True,
                'contagens_sao_projecoes_nao_servidores_unicos': True}


def _publish_status(mode, diagnostic):
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=STATUS_PATH.parent, prefix='.server-catalog-', suffix='.tmp')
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
            diagnostic = exc.code if isinstance(exc, CatalogReadError) else 'falha_na_leitura'
    with _lock:
        _snapshot, _loaded_at = snapshot, monotonic() if snapshot is not None else None
    if allowed_runtime() and (snapshot is not None or diagnostic or STATUS_PATH.exists()):
        try:
            _publish_status('leitura_preparada' if snapshot is not None else
                            'indisponivel' if diagnostic else 'desabilitado', diagnostic)
        except Exception:
            if logger:
                logger.warning('Telemetria do cadastro SQL indisponivel; fonte local preservada.')
    return snapshot is not None


def _display_enabled():
    from services.http_read_snapshot import read_once
    source = (CONFIG_PATH, os.environ.get('COMPUTERNAME'), os.environ.get('SENTINEL_RUNTIME_MODE'))
    return read_once('_server_catalog_display_mode', source, enabled)


def _lookup(record, regional):
    with _lock:
        if _loaded_at is None:
            return None
    if not _display_enabled():
        return None
    try:
        code = regional if regional is not None else record.get('regional')
        identifier = record.get('id')
        if (not isinstance(code, str) or not code or code != code.strip().upper()
                or not isinstance(identifier, str) or not identifier or identifier != identifier.strip()
                or record.get('regional', code) != code or record.get('codigo_regional', code) != code
                or record.get('ativo') is False or record.get('em_manutencao') is True
                or str(record.get('status')).lower() in {'maintenance', 'inativo', 'inactive', 'disabled'}):
            return None
        with _lock:
            age = monotonic() - _loaded_at if _loaded_at is not None else None
            if age is None or not 0 <= age <= SNAPSHOT_TTL_SECONDS or _snapshot is None:
                return None
            expected = deepcopy(_snapshot.get((code, identifier)))
        if expected is None or expected.get('ativo') is False or not record.get('ip'):
            return None
        for field in FIELDS:
            if field not in record:
                continue
            value = record[field]
            if field == 'ip':
                value = str(ipaddress.ip_address(value))
            elif field == 'ativo':
                if value is not None and type(value) is not bool:
                    return None
            else:
                value = _text(value)
            if value != expected[field]:
                return None
        return expected
    except Exception:
        return None


@timed_stage('catalog_projection')
def project_record(record, *, regional=None, audit_surface):
    if audit_surface not in READ_SURFACES:
        raise ValueError('Superficie de cadastro desconhecida.')
    result = dict(record)
    expected = _lookup(result, regional)
    if expected is not None:
        for field in FIELDS:
            if field in result:
                result[field] = expected[field]
    if _display_enabled():
        with _lock:
            surface = _surfaces.setdefault(audit_surface, {'fontes': {'postgresql': 0, 'cache_local': 0},
                                                         'ultima_projecao_em_utc': None})
            surface['fontes']['postgresql' if expected is not None else 'cache_local'] += 1
            surface['ultima_projecao_em_utc'] = _now().isoformat()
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

        _worker = threading.Thread(target=run, name='server-catalog-sql-reader', daemon=True)
        _worker.start()
        return _worker
