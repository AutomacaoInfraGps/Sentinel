"""Opt-in VPN SQL snapshot. No UI integration, equipment calls or SQL writes."""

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
_snapshot = {}
_loaded_at = None
_lock = threading.Lock()
_startup_lock = threading.Lock()
_worker = None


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
                'fallback_local_preservado': True, 'integracao_telas_ativada': False,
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
        _publish_status('leitura_preparada_sem_integracao_telas', len(data))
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


def lookup(record):
    with _lock:
        if _loaded_at is None:
            return None
    if (not enabled() or record.get('vpn_source') != 'fortimanager_proxy'
            or record.get('vdom_origem') != 'consulta_fortimanager'):
        return None
    key = tuple(record.get(field) for field in IDENTITY_FIELDS)
    if any(not isinstance(value, str) or not value for value in key):
        return None
    with _lock:
        age = monotonic() - _loaded_at if _loaded_at is not None else None
        item = _snapshot.get(key)
        if age is None or not 0 <= age <= SNAPSHOT_TTL_SECONDS or item is None:
            return None
        return dict(item)


def project(record):
    """Optional overlay; existing callers still own freshness and access checks."""
    original = dict(record)
    observation = lookup(original)
    if observation is None:
        return original
    if (original.get('ativo') is False or original.get('em_manutencao') is True
            or original.get('status') not in {'online', 'offline'}
            or original.get('regional') != observation.get('regional')):
        return original
    try:
        previous = datetime.fromisoformat(str(original['coletado_em']).replace('Z', '+00:00'))
        observed = datetime.fromisoformat(observation['coletado_em'])
        if previous.utcoffset() is None or observed > _now() or observed < previous:
            return original
        fields = ('status', 'coletado_em', 'ultima_verificacao', 'interface')
        if observed == previous:
            for field in ('status', 'ultima_verificacao', 'interface'):
                value = original.get(field)
                if field == 'interface' and value == 'N/A':
                    value = None
                if value != observation.get(field):
                    return original
        for field in fields:
            original[field] = observation[field]
        return original
    except (KeyError, TypeError, ValueError):
        return original


def start_reader(logger=None):
    global _worker
    # No startup hook is installed in this preparatory phase.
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
