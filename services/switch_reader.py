"""Disabled-by-default switch SQL memory reader; no UI hook or worker is installed."""

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import os
import threading
from time import monotonic
from zoneinfo import ZoneInfo

from scripts.database.audit_switch_postgres import COLUMNS, compare_rows
from scripts.database.import_firewall_cache import ImportErrorSafe, _observation
from scripts.database.import_switch_catalog import SOURCE, _scalar_text
from services.operational_postgres import SOURCE_TIMEZONE
from services.operational_switch_postgres import load_switch_publication


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-switches-read.json'
SNAPSHOT_TTL_SECONDS = 10
_snapshot = {}
_loaded_at = None
_lock = threading.Lock()
MAINTENANCE_FIELDS = {
    'em_manutencao': 'em_manutencao', 'maintenance_status': 'maintenance_status',
    'maintenance_type': 'maintenance_type', 'maintenanceid': 'maintenance_id',
    'maintenance_scope': 'maintenance_scope',
}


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


def prepare_snapshot(publication, rows, marker, now):
    """Require an exact, fully reconciled publication, not marker equality alone."""
    if (not publication.full_inventory or not publication.rows
            or now.utcoffset() is None or publication.published_at > now):
        raise ValueError('Inventario completo de switches nao confirmado.')
    report = compare_rows(publication, rows, marker)
    if not report['marcador_confere_com_publicacao'] or not report['conteudo_integral_confere']:
        raise ValueError('Evidencia SQL de switches nao confere com a publicacao.')
    result = {}
    for row in rows:
        if not row[-1]:
            continue
        item = dict(zip(COLUMNS, row[:-1]))
        if item['ultima_verificacao'] is not None and item['ultima_verificacao'] > now:
            raise ValueError('Observacao SQL de switches futura.')
        result[(item['tipo_origem'], item['id_origem'])] = item
    return result


def fetch_snapshot():
    if not allowed_runtime():
        raise ValueError('Leitura SQL de switches restrita ao Rigel fora de HML.')
    publication = load_switch_publication()
    from services.operational_postgres import connect_collector, _identity

    with connect_collector(read_only=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            cursor.execute("SET LOCAL statement_timeout='3s'")
            _identity(cursor)
            cursor.execute('''SELECT publicado_em,conteudo_sha256
                FROM operacional.sincronizacoes_switches WHERE fonte=%s''', (SOURCE,))
            marker = cursor.fetchone()
            fields = ','.join('host(ip)' if name == 'ip' else name for name in COLUMNS)
            cursor.execute(f'SELECT {fields},presente_no_snapshot FROM operacional.switches WHERE fonte=%s', (SOURCE,))
            rows = cursor.fetchall()
    return prepare_snapshot(publication, rows, marker, _now())


def _clear():
    global _snapshot, _loaded_at
    with _lock:
        _snapshot, _loaded_at = {}, None


def refresh(logger=None):
    global _snapshot, _loaded_at
    if not enabled():
        _clear()
        return False
    try:
        snapshot = fetch_snapshot()
        if not enabled():
            _clear()
            return False
        with _lock:
            _snapshot, _loaded_at = snapshot, monotonic()
        return True
    except Exception:
        _clear()
        (logger or logging.getLogger(__name__)).warning(
            'Leitura SQL de switches indisponivel; fallback local preservado.')
        return False


def _batch_snapshot():
    with _lock:
        if _loaded_at is None:
            return None
    if not enabled():
        return None
    with _lock:
        age = monotonic() - _loaded_at if _loaded_at is not None else None
        return dict(_snapshot) if age is not None and 0 <= age <= SNAPSHOT_TTL_SECONDS else None


def _find(snapshot, record, cache_key=None):
    if snapshot is None:
        return None
    if record.get('local_only') is not None and type(record['local_only']) is not bool:
        return None
    if record.get('local_only') is True:
        if not isinstance(cache_key, str) or not cache_key.strip():
            return None
        identity = ('local', cache_key.strip().casefold())
    else:
        identifier = record.get('hostid')
        identifier = str(identifier) if type(identifier) is int else identifier
        if not isinstance(identifier, str) or not identifier.isascii() or not identifier.isdigit() or identifier.startswith('0'):
            return None
        identity = ('zabbix', identifier)
    return snapshot.get(identity)


def lookup(record, *, cache_key=None):
    item = _find(_batch_snapshot(), record, cache_key)
    return dict(item) if item is not None else None


def _project(record, observation):
    original = dict(record)
    if any(original.get(key) is not None and type(original[key]) is not bool
           for key in ('ativo', 'em_manutencao')):
        return original
    if (observation is None or original.get('ativo') is False
            or original.get('em_manutencao') is True
            or original.get('status') not in {'online', 'offline', 'warning'}
            or observation['status'] not in {'online', 'offline', 'warning', 'maintenance', 'inativo'}
            or original.get('regional') != observation['regional_origem']
            or original.get('ip') not in {observation['endereco'], observation['ip']}):
        return original
    try:
        zone = ZoneInfo(SOURCE_TIMEZONE)
        previous = _observation(original.get('ultima_verificacao'), zone)
        observed = observation['ultima_verificacao']
        if previous is None or observed is None or observed < previous or observed > _now():
            return original
        warnings = original.get('warning_problemas')
        if warnings is not None and not isinstance(warnings, list):
            return original
        if (len(warnings) if warnings is not None else None) != observation['alertas_ativos']:
            return original
        values = {'status': observation['status']}
        for local, sql in MAINTENANCE_FIELDS.items():
            value = original.get(local)
            if local not in {'em_manutencao', 'maintenance_scope'}:
                value = _scalar_text(value, 120)
            if observed == previous and value != observation[sql]:
                return original
            if observation[sql] != value:
                values[local] = observation[sql]
        if observed == previous:
            return original
        if original.get('status') != observation['status'] and (warnings or any(
                original.get(key) for key in ('status_reason', 'status_details', 'warning_resumo'))):
            return original
        stamp = datetime.fromisoformat(original['ultima_verificacao'].strip().replace('Z', '+00:00'))
        values['ultima_verificacao'] = (
            observed.astimezone(zone).replace(tzinfo=None).isoformat() if stamp.tzinfo is None
            else observed.astimezone(stamp.tzinfo).isoformat())
        original.update(values)
        return original
    except (ValueError, TypeError, KeyError, ImportErrorSafe):
        return original


def project_records(records, *, cache_keys=None):
    records = list(records)
    keys = list(cache_keys) if cache_keys is not None else [None] * len(records)
    if len(keys) != len(records):
        raise ValueError('Quantidade de chaves de switches divergente.')
    if not records:
        return []
    snapshot = _batch_snapshot()
    return [_project(item, _find(snapshot, item, key)) for item, key in zip(records, keys)]


def project(record, *, cache_key=None):
    return project_records([record], cache_keys=[cache_key])[0]
