"""Disabled-by-default UniFi AP reader; no UI hooks, worker or collectors."""

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
from time import monotonic

from scripts.database.audit_ap_postgres import AP_COLUMNS, SITE_FIELDS, _index, compare_rows
from scripts.database.audit_ap_sources import _mac
from services.operational_ap_postgres import PUBLICATION_PATH, load_ap_publication


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-aps-read.json'
SNAPSHOT_TTL_SECONDS = 10
_snapshot = {}
_loaded_at = None
_lock = threading.Lock()
FAILURE_CODES = frozenset({
    'contexto_nao_autorizado', 'data_invalida', 'publicacao_futura', 'estrutura_invalida',
    'conteudo_divergente', 'observacao_futura', 'falha_na_leitura',
})


class ApReadError(ValueError):
    def __init__(self, code):
        self.code = code if code in FAILURE_CODES else 'falha_na_leitura'
        super().__init__('Leitura SQL de antenas nao confirmada; fallback local preservado.')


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


def prepare_snapshot(publication, controller_rows, site_rows, ap_rows, marker_rows, now):
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ApReadError('data_invalida')
    if publication.captured_at > now:
        raise ApReadError('publicacao_futura')
    try:
        report = compare_rows(publication, controller_rows, site_rows, ap_rows, marker_rows)
        database = _index(ap_rows)
        sites = _index(site_rows, sites=True)
    except Exception:
        raise ApReadError('estrutura_invalida') from None
    if not report['conteudo_publicado_confere_com_sql']:
        raise ApReadError('conteudo_divergente')
    result = {}
    # An incremental publication is not an inventory deletion instruction.
    for published in publication.catalog.aps:
        row = database[published[:2]]
        site = sites[(row[0], row[2])]
        if (row[11] is None or site[5] is None or row[11] != site[5]
                or row[11] > publication.captured_at):
            raise ApReadError('observacao_futura')
        item = dict(zip(AP_COLUMNS, row))
        item.update(site_nome=site[2], codigo_regional=site[3], vinculo_regional=site[4])
        result[row[:2]] = item
    return result


def fetch_snapshot():
    if not allowed_runtime():
        raise ApReadError('contexto_nao_autorizado')
    try:
        publication = load_ap_publication(PUBLICATION_PATH)
        from services.operational_postgres import connect_collector, _identity

        with connect_collector(read_only=True) as connection:
            with connection.cursor() as cursor:
                cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                cursor.execute("SET LOCAL statement_timeout='3s'")
                _identity(cursor)
                cursor.execute('SELECT id,host,porta FROM operacional.controladoras_unifi')
                controllers = cursor.fetchall()
                cursor.execute('SELECT ' + ','.join(SITE_FIELDS) + ' FROM operacional.sites_unifi')
                sites = cursor.fetchall()
                fields = ','.join('host(ip)' if name == 'ip' else name for name in AP_COLUMNS)
                cursor.execute('SELECT ' + fields + ' FROM operacional.aps_unifi')
                aps = cursor.fetchall()
                cursor.execute('SELECT controladora_id,mac,coletado_em,conteudo_sha256 FROM operacional.sincronizacoes_aps')
                markers = cursor.fetchall()
        return prepare_snapshot(publication, controllers, sites, aps, markers, _now())
    except ApReadError:
        raise
    except Exception:
        raise ApReadError('falha_na_leitura') from None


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
    except Exception as exc:
        _clear()
        code = exc.code if isinstance(exc, ApReadError) else 'falha_na_leitura'
        if logger is not None:
            logger.warning('Leitura SQL de antenas indisponivel; fallback local preservado. codigo=%s', code)
        return False


def lookup(record, *, controller, site, regional):
    if not allowed_runtime() or not isinstance(record, dict):
        return None
    with _lock:
        if _loaded_at is None:
            return None
    if not enabled():
        return None
    if any(not isinstance(value, str) or not value.strip() or value != value.strip()
           for value in (controller, site, regional)):
        return None
    mac = _mac(record.get('mac'))
    if mac is None:
        return None
    mac = ':'.join(mac[index:index + 2] for index in range(0, 12, 2))
    if (record.get('site_id', site) != site or record.get('controladora_id', controller) != controller
            or record.get('regional', regional) != regional or record.get('codigo_regional', regional) != regional):
        return None
    with _lock:
        age = monotonic() - _loaded_at if _loaded_at is not None else None
        if age is None or not 0 <= age <= SNAPSHOT_TTL_SECONDS:
            return None
        item = _snapshot.get((controller, mac))
        if item is None or item['site_id'] != site or item['codigo_regional'] != regional:
            return None
        return deepcopy(item)
