"""Optional RJ VM registration reader; observations, access data and remote actions are excluded."""

from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
from time import monotonic

from scripts.database.audit_vm_postgres import _index, _source, SOURCE_FIELDS
from scripts.database.import_vm_catalog import SOURCE_ID, APPROVED_REGIONAL, build_vm_catalog
from scripts.database.import_switch_catalog import _load
from services.operational_postgres import _identity

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-vm-catalog-read.json'
SOURCE_PATH = ROOT / 'data/vms.json'
REGIONAL_PATH = ROOT / 'estrutura_regionais.json'
STATUS_PATH = ROOT / 'output/vm_catalog_postgres_read_status.json'
READ_SURFACES = ('vms', 'relatorio_vm', 'api_vms', 'api_vms_regional', 'exportacao_vms')
FIELDS = ('id', 'name', 'ip', 'regional', 'description')
SQL_COLUMNS = 'id_origem,nome,host(ip),codigo_regional,regional_origem,regra_vinculo,descricao'
FAILURE_CODES = frozenset({'contexto_nao_autorizado', 'cadastro_divergente', 'falha_na_leitura'})
FALLBACK_REASONS = frozenset({'snapshot_indisponivel', 'identidade_nao_confirmada', 'cadastro_divergente'})
REFRESH_SECONDS = 5
SNAPSHOT_TTL_SECONDS = 10
_snapshot = None
_loaded_at = None
_lock = threading.Lock()
_startup_lock = threading.Lock()
_worker = None
_surfaces = {}
_started_at = datetime.now(timezone.utc).isoformat()


class VMReadError(ValueError):
    def __init__(self, code):
        self.code = code if code in FAILURE_CODES else 'falha_na_leitura'
        super().__init__('Cadastro SQL de VMs nao confirmado; fonte local preservada.')


def _now():
    return datetime.now(timezone.utc)


def allowed_runtime():
    return (os.environ.get('COMPUTERNAME', '').upper() == 'RIGEL'
            and os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() == 'production')


def enabled():
    from services import vm_storage
    try:
        if vm_storage.enabled():
            return False
    except Exception:
        return False
    if not allowed_runtime():
        return False
    try:
        value = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'))
        return isinstance(value, dict) and value.get('enabled') is True
    except (OSError, ValueError):
        return False


def prepare_snapshot(raw_source, raw_regionals, source, rows, parents):
    _source(source)
    native = _load(raw_source)
    if not isinstance(native, list) or not native or any(not isinstance(item, dict) for item in native):
        raise VMReadError('cadastro_divergente')
    projection = []
    for record in native:
        item = {field: record[field] for field in FIELDS if field in record}
        if 'ipAddresses' in record:
            item['ipAddresses'] = record['ipAddresses']
        # Private parser placeholders: no actual observation is validated or projected here.
        item.update(status='unknown', last_check=None)
        projection.append(item)
    catalog = build_vm_catalog(json.dumps(projection, ensure_ascii=True).encode(), raw_regionals)
    if any(len(row) != 7 for row in rows):
        raise VMReadError('cadastro_divergente')
    database = _index([(*row, 'unknown', None) for row in rows], _now())
    expected = _index(catalog.rows, _now())
    parent_index = {}
    for row in parents:
        if len(row) != 2 or not isinstance(row[0], str) or row[0] in parent_index or type(row[1]) is not bool:
            raise VMReadError('cadastro_divergente')
        parent_index[row[0]] = row[1]
    if expected != database or parent_index.get(APPROVED_REGIONAL) is not True:
        raise VMReadError('cadastro_divergente')
    return {key: dict(zip(FIELDS, (row[0], row[1], row[2], row[4], row[6]))) for key, row in database.items()}


def fetch_snapshot():
    from services import vm_storage
    if vm_storage.enabled():
        raise VMReadError('contexto_nao_autorizado')
    if not allowed_runtime():
        raise VMReadError('contexto_nao_autorizado')
    try:
        raw = SOURCE_PATH.read_bytes(), REGIONAL_PATH.read_bytes()
        from services.operational_postgres import connect_collector
        with connect_collector(read_only=True) as connection:
            with connection.cursor() as cursor:
                cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                cursor.execute("SET LOCAL statement_timeout='5s'")
                _identity(cursor)
                cursor.execute('SELECT ' + ','.join(SOURCE_FIELDS) + ' FROM operacional.fontes_cadastro_vms WHERE id=%s', (SOURCE_ID,))
                source = cursor.fetchone()
                cursor.execute('SELECT ' + SQL_COLUMNS + ' FROM operacional.maquinas_virtuais WHERE fonte_id=%s', (SOURCE_ID,))
                rows = cursor.fetchall()
                cursor.execute('SELECT codigo,presente_no_cadastro FROM operacional.regionais')
                parents = cursor.fetchall()
        snapshot = prepare_snapshot(*raw, source, rows, parents)
        if (SOURCE_PATH.read_bytes(), REGIONAL_PATH.read_bytes()) != raw:
            raise VMReadError('cadastro_divergente')
        return snapshot
    except VMReadError:
        raise
    except Exception:
        raise VMReadError('falha_na_leitura') from None


def read_audit_snapshot():
    with _lock:
        return {'desde_inicio_processo_em_utc': _started_at, 'por_superficie': deepcopy(_surfaces),
                'escopo': 'somente_cadastro_vms_rj_revisado', 'contagens_sao_projecoes_nao_vms_unicas': True}


def _write_status(payload):
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=STATUS_PATH.parent, prefix='.vm-catalog-read-', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump(payload, stream, allow_nan=False)
        os.replace(temporary, STATUS_PATH)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _publish_status(mode, diagnostic):
    _write_status({'modo': mode, 'consultado_em_utc': _now().isoformat(),
                   'diagnostico': diagnostic if diagnostic in FAILURE_CODES else None,
                   'leituras_observadas': read_audit_snapshot()})


def _refresh_primary(logger=None):
    global _snapshot, _loaded_at
    from scripts.database.migrate_vm_runtime import inspect
    from services import vm_storage
    report = None
    try:
        report = inspect(vm_storage.repository())
    except Exception:
        pass
    with _lock:
        _snapshot, _loaded_at = None, None
    try:
        _write_status({
            'modo': 'persistencia_sql_preparada' if report is not None else 'indisponivel',
            'consultado_em_utc': _now().isoformat(),
            'diagnostico': None if report is not None else 'falha_na_leitura',
            'backend': 'postgresql_exclusivo', 'fallback_local_permitido': False,
            'marcador_sql_presente': report['marcador_sql_presente'] if report is not None else False,
            'vms_confirmadas': report['vms_confirmadas'] if report is not None else None,
            'leituras_observadas': {'desde_inicio_processo_em_utc': _started_at,
                                   'por_superficie': {}, 'operacoes_de_usuario_nao_contabilizadas': True},
        })
    except Exception:
        if logger:
            logger.warning('Telemetria primaria de VMs indisponivel.')
    return report is not None


def refresh(logger=None):
    global _snapshot, _loaded_at
    from services import vm_storage
    try:
        primary = vm_storage.enabled()
    except Exception:
        primary = None
    if primary is True:
        return _refresh_primary(logger)
    snapshot, diagnostic = None, None
    if primary is None:
        diagnostic = 'falha_na_leitura'
    if enabled():
        try:
            snapshot = fetch_snapshot()
            if not enabled():
                snapshot = None
        except Exception as exc:
            diagnostic = exc.code if isinstance(exc, VMReadError) else 'falha_na_leitura'
    with _lock:
        _snapshot, _loaded_at = snapshot, monotonic() if snapshot is not None else None
    if allowed_runtime() and (snapshot is not None or diagnostic or STATUS_PATH.exists()):
        try:
            _publish_status('leitura_preparada' if snapshot is not None else
                            'indisponivel' if diagnostic else 'desabilitado', diagnostic)
        except Exception:
            if logger:
                logger.warning('Telemetria do cadastro SQL de VMs indisponivel; fonte local preservada.')
    return snapshot is not None


def project_records(records, *, audit_surface):
    if audit_surface not in READ_SURFACES:
        raise ValueError('Superficie de cadastro de VMs desconhecida.')
    result = deepcopy(records)
    active = enabled()
    with _lock:
        age = monotonic() - _loaded_at if _loaded_at is not None else None
        snapshot = deepcopy(_snapshot) if active and age is not None and 0 <= age <= SNAPSHOT_TTL_SECONDS else None
    identities = Counter(item.get('id') for item in result if isinstance(item, dict) and isinstance(item.get('id'), str))
    for item in result:
        key = item.get('id') if isinstance(item, dict) else None
        expected = snapshot.get(key) if snapshot is not None and isinstance(key, str) else None
        reason = None
        if snapshot is None:
            reason = 'snapshot_indisponivel'
        elif expected is None or identities[key] != 1:
            reason = 'identidade_nao_confirmada'
        elif not all(field in item for field in ('id', 'name', 'ip', 'regional')) or any(
                (item[field] if item[field] != '' else None) != expected[field] for field in FIELDS if field in item):
            reason = 'cadastro_divergente'
        if reason is None:
            for field in FIELDS:
                if field in item and (expected[field] is not None or item[field] is None):
                    item[field] = expected[field]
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

        _worker = threading.Thread(target=run, name='vm-catalog-sql-reader', daemon=True)
        _worker.start()
        return _worker
