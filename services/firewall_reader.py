"""Disabled-by-default firewall/license memory reader; no worker or web integration."""

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
from time import monotonic

from scripts.database.audit_firewall_postgres import (
    CACHE_PATH, FIREWALL_FIELDS, LICENSE_FIELDS, _present, compare_rows,
)
from services.operational_postgres import prepare_snapshot as prepare_cache_snapshot


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-firewalls-read.json'
SNAPSHOT_TTL_SECONDS = 10
_snapshot = {}
_loaded_at = None
_lock = threading.Lock()
FAILURE_CODES = frozenset({
    'contexto_nao_autorizado', 'data_invalida', 'publicacao_futura', 'estrutura_invalida',
    'marcador_divergente', 'conteudo_divergente', 'observacao_futura', 'falha_na_leitura',
})


class FirewallReadError(ValueError):
    def __init__(self, code):
        self.code = code if code in FAILURE_CODES else 'falha_na_leitura'
        super().__init__('Leitura SQL de firewalls nao confirmada; fallback local preservado.')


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


def prepare_snapshot(publication, firewall_rows, license_rows, marker, now):
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise FirewallReadError('data_invalida')
    if publication.published_at > now:
        raise FirewallReadError('publicacao_futura')
    try:
        report = compare_rows(publication, firewall_rows, license_rows, marker)
        firewalls, _ = _present(firewall_rows)
        licenses, _ = _present(license_rows, licenses=True)
    except Exception:
        raise FirewallReadError('estrutura_invalida') from None
    if not report['marcador_confere_com_cache']:
        raise FirewallReadError('marcador_divergente')
    if (not report['conteudo_integral_confere']
            or report['licencas_presentes_sem_firewall_presente']
            or report['indicador_licencas_informadas_divergente_no_banco']):
        raise FirewallReadError('conteudo_divergente')
    by_serial = {}
    for row in licenses.values():
        # Expiry may be in the future; evidence timestamps may not exceed this publication.
        if any(row[index] is not None and row[index] > publication.published_at for index in (8, 13)):
            raise FirewallReadError('observacao_futura')
        by_serial.setdefault(row[0], []).append(dict(zip(LICENSE_FIELDS[1:], row[1:])))
    result = {}
    for row in firewalls.values():
        if row[7] is not None and row[7] > publication.published_at:
            raise FirewallReadError('observacao_futura')
        item = dict(zip(FIREWALL_FIELDS, row))
        item['licencas'] = tuple(sorted(by_serial.get(row[1], []), key=lambda license: (license['nome'], license['tipo'] or '')))
        result[(row[0], row[1])] = item
    return result


def fetch_snapshot():
    if not allowed_runtime():
        raise FirewallReadError('contexto_nao_autorizado')
    try:
        publication = prepare_cache_snapshot(json.loads(CACHE_PATH.read_text(encoding='utf-8-sig')))
        from services.operational_postgres import connect_collector, _identity

        with connect_collector(read_only=True) as connection:
            with connection.cursor() as cursor:
                cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                cursor.execute("SET LOCAL statement_timeout='3s'")
                _identity(cursor)
                cursor.execute("SELECT coleta_publicada_em,conteudo_sha256 FROM operacional.sincronizacoes WHERE fonte='firewalls'")
                marker = cursor.fetchone()
                fields = ','.join('host(ip)' if field == 'ip' else field for field in FIREWALL_FIELDS)
                cursor.execute(f'SELECT {fields},presente_no_snapshot FROM operacional.firewalls')
                firewalls = cursor.fetchall()
                fields = ','.join('f.serial' if field == 'serial' else f'l.{field}' for field in LICENSE_FIELDS)
                cursor.execute(f'''SELECT {fields},l.presente_no_snapshot FROM operacional.licencas_firewall l
                    JOIN operacional.firewalls f ON f.id=l.firewall_id''')
                licenses = cursor.fetchall()
        return prepare_snapshot(publication, firewalls, licenses, marker, _now())
    except FirewallReadError:
        raise
    except Exception:
        raise FirewallReadError('falha_na_leitura') from None


def _clear():
    global _snapshot, _loaded_at
    with _lock:
        _snapshot, _loaded_at = {}, None


def refresh():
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
        return False


def lookup(record, *, regional=None):
    with _lock:
        if _loaded_at is None:
            return None
    if not enabled():
        return None
    code = record.get('regional') if regional is None else regional
    serial = record.get('serial')
    if (not isinstance(code, str) or not code.strip() or code != code.strip()
            or not isinstance(serial, str) or not serial.strip()
            or (regional is not None and record.get('regional') not in (None, code))
            or record.get('codigo_regional', code) != code):
        return None
    with _lock:
        age = monotonic() - _loaded_at if _loaded_at is not None else None
        if age is None or not 0 <= age <= SNAPSHOT_TTL_SECONDS:
            return None
        return deepcopy(_snapshot.get((code, serial.strip().upper())))
