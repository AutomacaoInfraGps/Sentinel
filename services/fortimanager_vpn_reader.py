"""Opt-in VPN SQL snapshot. UI batches never open SQL or call equipment."""

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
from time import monotonic

from scripts.database.capture_fortimanager_vpns import SOURCE, encode, project as validate_projection
from scripts.database.import_fortimanager_vpns import VPN_COLUMNS


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-fortimanager-vpns-read.json'
STATUS_PATH = ROOT / 'output/fortimanager_vpns_postgres_read_status.json'
REFRESH_SECONDS = 5
SNAPSHOT_TTL_SECONDS = 10
IDENTITY_FIELDS = ('device_namespace', 'device', 'vdom', 'tunel')
READ_SURFACES = (
    'vpns', 'detalhe_regional', 'regionais', 'notificacoes',
    'mapa', 'fluxo_neural', 'exportacao_fluxo_neural',
)
_snapshot = {}
_loaded_at = None
_lock = threading.Lock()
_startup_lock = threading.Lock()
_worker = None
_read_counts = {'postgresql': 0, 'cache_local': 0}
_last_projection = None
_surface_reads = {}
_started_at = datetime.now(timezone.utc).isoformat()


def _now():
    return datetime.now(timezone.utc)


def enabled():
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        return False
    try:
        value = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'))
        return isinstance(value, dict) and value.get('enabled') is True
    except (OSError, ValueError):
        return False


def _moment(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError('Data de observacao SQL invalida.')
    return value.astimezone(timezone.utc)


def prepare_snapshot(rows, regionals, marker, now):
    """Validate the entire committed observation, never infer IDs or timestamps."""
    now = _moment(now)
    if (not rows or marker is None or len(marker) != 3
            or type(marker[0]) is not int or marker[0] != len(rows)):
        raise ValueError('Publicacao SQL incompleta.')
    records = []
    for row in rows:
        if len(row) != len(VPN_COLUMNS):
            raise ValueError('Registro SQL invalido.')
        item = dict(zip(VPN_COLUMNS, row))
        if (item['fonte_id'] != SOURCE or item['via_coleta'] != 'fortimanager_proxy'
                or item['vdom_origem'] != 'consulta_fortimanager'):
            raise ValueError('Fonte SQL divergente.')
        collected, captured = _moment(item['coletado_em']), _moment(item['capturado_em'])
        if not collected <= captured <= now or collected != _moment(marker[1]):
            raise ValueError('Data SQL futura ou divergente.')
        records.append({
            'device_namespace': item['dispositivo_namespace'], 'device': item['dispositivo_nome'],
            'vdom': item['vdom'], 'tunel': item['tunel'], 'regional': item['regional_origem'],
            'interface': item['interface'], 'status': item['status'],
            'coletado_em': collected.isoformat(), 'ultima_verificacao': item['hora_verificacao_legada'],
            'vpn_source': item['via_coleta'], 'vdom_origem': item['vdom_origem'],
        })
    if (not isinstance(regionals, (list, tuple)) or not regionals
            or any(not isinstance(code, str) for code in regionals)
            or len(set(regionals)) != len(regionals)):
        raise ValueError('Catalogo SQL invalido.')
    projected = validate_projection(
        encode({'groups': {'vpns': {'source': 'vpn_manual', 'records': records}}}),
        encode({'regionais': {code: {} for code in regionals}}),
    )
    if projected['sha256_projecao'] != marker[2]:
        raise ValueError('Evidencia SQL diverge da publicacao confirmada.')
    by_key = {tuple(item[key] for key in IDENTITY_FIELDS): item for item in projected['vpns']}
    result = {}
    for raw, item in zip(rows, records):
        key = tuple(item[field] for field in IDENTITY_FIELDS)
        validated = by_key[key]
        if (raw[5], raw[7]) != (validated['codigo_regional'], validated['vinculo_regional']):
            raise ValueError('Vinculo SQL divergente do cadastro.')
        result[key] = dict(item)
    return result


def fetch_snapshot():
    from services.operational_postgres import connect_collector, _identity

    with connect_collector(read_only=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            cursor.execute("SET LOCAL statement_timeout='3s'")
            _identity(cursor)
            cursor.execute('''SELECT quantidade_vpns,coletado_em,projecao_sha256
                FROM operacional.sincronizacoes_vpns_fortimanager WHERE fonte_id=%s''', (SOURCE,))
            marker = cursor.fetchone()
            cursor.execute('SELECT ' + ','.join(VPN_COLUMNS)
                           + ' FROM operacional.vpns_fortimanager WHERE fonte_id=%s'
                           + ' AND presente_na_captura ORDER BY dispositivo_namespace,dispositivo_nome,vdom,tunel',
                           (SOURCE,))
            rows = cursor.fetchall()
            cursor.execute('SELECT codigo FROM operacional.regionais WHERE presente_no_cadastro ORDER BY codigo')
            regionals = [row[0] for row in cursor.fetchall()]
    return prepare_snapshot(rows, regionals, marker, _now())


def _publish_status(mode, count):
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=STATUS_PATH.parent, prefix='.fm-vpn-read-', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump({
                'modo': mode, 'vpns': count, 'leitura_postgresql_habilitada': enabled(),
                'consultado_em_utc': _now().isoformat(),
                'fallback_local_preservado': True, 'integracao_telas_ativada': enabled(),
                'superficies_preparadas': list(READ_SURFACES), 'leituras_observadas': read_audit_snapshot(),
            }, stream, ensure_ascii=True, allow_nan=False)
        os.replace(temporary, STATUS_PATH)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _clear():
    global _snapshot, _loaded_at
    with _lock:
        _snapshot, _loaded_at = {}, None


def refresh(logger=None):
    global _snapshot, _loaded_at
    if not enabled():
        _clear()
        if STATUS_PATH.exists():
            try:
                _publish_status('desabilitado', 0)
            except Exception:
                pass
        return False
    try:
        data = fetch_snapshot()
        if not enabled():
            _clear()
            return False
        with _lock:
            _snapshot, _loaded_at = data, monotonic()
        _publish_status('leitura_preparada', len(data))
        return True
    except Exception:
        _clear()
        if logger:
            logger.warning('Leitura SQL de VPNs FortiManager indisponivel; fallback local preservado.')
        try:
            _publish_status('indisponivel_fallback_local', 0)
        except Exception:
            pass
        return False


def _batch_snapshot():
    with _lock:
        if _loaded_at is None:
            return None
    if not enabled():
        return None
    with _lock:
        age = monotonic() - _loaded_at if _loaded_at is not None else None
        if age is None or not 0 <= age <= SNAPSHOT_TTL_SECONDS:
            return None
        return dict(_snapshot)


def _find(snapshot, record):
    if (snapshot is None or record.get('vpn_source') != 'fortimanager_proxy'
            or record.get('vdom_origem') != 'consulta_fortimanager'):
        return None
    key = tuple(record.get(field) for field in IDENTITY_FIELDS)
    if any(not isinstance(value, str) or not value for value in key):
        return None
    return snapshot.get(key)


def lookup(record):
    item = _find(_batch_snapshot(), record)
    return dict(item) if item is not None else None


def _project_observation(record, observation):
    original = dict(record)
    if observation is None:
        return original, 'cache_local'
    if (original.get('ativo') is False or original.get('em_manutencao') is True
            or original.get('status') not in {'online', 'offline'}
            or original.get('regional') != observation.get('regional')):
        return original, 'cache_local'
    try:
        previous = datetime.fromisoformat(str(original['coletado_em']).replace('Z', '+00:00'))
        observed = datetime.fromisoformat(observation['coletado_em'])
        if previous.utcoffset() is None or observed > _now() or observed < previous:
            return original, 'cache_local'
        fields = ('status', 'coletado_em', 'ultima_verificacao', 'interface')
        if observed == previous:
            for field in ('status', 'ultima_verificacao', 'interface'):
                value = original.get(field)
                if field == 'interface' and value == 'N/A':
                    value = None
                if value != observation.get(field):
                    return original, 'cache_local'
        for field in fields:
            value = observation[field]
            if value is None and field not in original:
                continue
            if field == 'interface' and value is None and original.get(field) == 'N/A':
                continue
            original[field] = value
        return original, 'postgresql'
    except (KeyError, TypeError, ValueError):
        return original, 'cache_local'


def project_records(records, *, audit_surface='vpns'):
    """One memory snapshot/config check per page; freshness/scope remain with callers."""
    global _last_projection
    if audit_surface not in READ_SURFACES:
        raise ValueError('Superficie de leitura desconhecida.')
    from services import vpn_observation_storage
    if vpn_observation_storage.enabled():
        return vpn_observation_storage.project_records(records)
    records = list(records)
    if not records:
        return []
    snapshot = _batch_snapshot()
    counts = {'postgresql': 0, 'cache_local': 0}
    result = []
    for record in records:
        projected, source = _project_observation(record, _find(snapshot, record))
        result.append(projected)
        counts[source] += 1
    with _lock:
        stamp = _now().isoformat()
        if audit_surface == 'vpns':
            for source, count in counts.items():
                _read_counts[source] += count
            _last_projection = stamp
        else:
            surface = _surface_reads.setdefault(audit_surface, {
                'fontes': {'postgresql': 0, 'cache_local': 0},
                'ultima_projecao_em_utc': None,
            })
            for source, count in counts.items():
                surface['fontes'][source] += count
            surface['ultima_projecao_em_utc'] = stamp
    return result


def project(record):
    return project_records([record])[0]


def read_audit_snapshot():
    with _lock:
        return {
            'superficie': 'vpns', 'fontes': dict(_read_counts),
            'desde_inicio_processo_em_utc': _started_at,
            'ultima_projecao_em_utc': _last_projection,
            'contagens_sao_projecoes_nao_vpns_unicas': True,
            'por_superficie': {
                'vpns': {'fontes': dict(_read_counts), 'ultima_projecao_em_utc': _last_projection},
                **{name: {'fontes': dict(item['fontes']),
                          'ultima_projecao_em_utc': item['ultima_projecao_em_utc']}
                   for name, item in _surface_reads.items()},
            },
        }


def start_reader(logger=None):
    global _worker
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        return None
    with _startup_lock:
        if _worker is not None and _worker.is_alive():
            return _worker

        def run():
            while True:
                refresh(logger or logging.getLogger(__name__))
                threading.Event().wait(REFRESH_SECONDS)

        _worker = threading.Thread(target=run, name='fortimanager-vpn-sql-reader', daemon=True)
        _worker.start()
        return _worker
