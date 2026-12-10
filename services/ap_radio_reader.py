"""Disabled native RF reader preparation; no worker, UI integration or collection."""

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
from time import monotonic

from scripts.database.capture_ap_radio_catalog import _controller, _encode, capture_payload, destination_status
from scripts.database.import_ap_radio_catalog import SOURCE, SOURCE_COLUMNS, TABLE_COLUMNS, build_catalog
from scripts.database.sync_ap_radio_catalog import MARKER_COLUMNS, RF_TABLES, _report, _state
from services.operational_ap_radios import read_current_catalog
from services.unifi_radio_collection import _mac

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-ap-radios-read.json'
SNAPSHOT_TTL_SECONDS = 10
FAILURE_CODES = frozenset({'contexto_nao_autorizado', 'data_invalida', 'conteudo_divergente',
                           'marcador_divergente', 'vinculos_divergentes', 'falha_na_leitura'})
_snapshot = None
_loaded_at = None
_lock = threading.Lock()


class RadioReadError(ValueError):
    def __init__(self, code):
        self.code = code if code in FAILURE_CODES else 'falha_na_leitura'
        super().__init__('Leitura RF SQL nao confirmada; evidencia local preservada.')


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


def _same(left, right):
    # SQL double precision may return floats for native integer percentages, but never booleans.
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (tuple, list)) and isinstance(right, (tuple, list)):
        return len(left) == len(right) and all(_same(a, b) for a, b in zip(left, right))
    return left == right


def prepare_snapshot(catalog, state, destination, now):
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise RadioReadError('data_invalida')
    initial, marker, rows = state
    source = catalog.rows['fontes_radios_unifi'][0]
    if (len(initial) != len(SOURCE_COLUMNS) or len(source) != len(SOURCE_COLUMNS)
            or not isinstance(initial[5], datetime) or initial[5].utcoffset() is None
            or source[5] > now or initial[5] > now):
        raise RadioReadError('data_invalida')
    if destination.get('destino_compativel') is not True or not _same(initial[:5], source[:5]):
        raise RadioReadError('vinculos_divergentes')
    if (marker is None or len(marker) != len(MARKER_COLUMNS)
            or not isinstance(marker[0], datetime) or marker[0].utcoffset() is None or marker[0] > now):
        raise RadioReadError('marcador_divergente')
    for table in RF_TABLES:
        identities = set()
        active = []
        for row in rows[table]:
            size = 3 if table == RF_TABLES[0] else 4
            if (len(row) != len(TABLE_COLUMNS[table]) + 1 or type(row[-1]) is not bool
                    or row[0] != SOURCE or row[:size] in identities):
                raise RadioReadError('conteudo_divergente')
            identities.add(row[:size])
            if row[-1]:
                active.append(row[:-1])
        if not _same(tuple(sorted(active)), catalog.rows[table]):
            raise RadioReadError('conteudo_divergente')
    if not _report(state, catalog, destination)['conteudo_atual_confere']:
        raise RadioReadError('conteudo_divergente')
    if (any(type(count) is not int or count < 0 for count in marker[-3:])
            or not _same(marker[-3:], tuple(len(catalog.rows[table]) for table in RF_TABLES))
            or marker[3] != catalog.payload['sha256_projecao']):
        raise RadioReadError('marcador_divergente')
    # Rebuild the synchronized capture's fingerprint, not the new query capture's clock/hash.
    frozen = dict(catalog.payload, capturado_em=marker[0].astimezone(timezone.utc).isoformat(),
                  publicacao_textual=marker[1], sha256_arquivo_origem=marker[2],
                  sha256_projecao=marker[3], digest_carga=marker[4])
    try:
        build_catalog(_encode(frozen))
    except Exception:
        raise RadioReadError('marcador_divergente') from None
    return {'controller': deepcopy(catalog.payload['controladora']),
            'aps': {(source[2], ap['mac']): deepcopy(ap) for ap in catalog.payload['aps']},
            'sincronizado_em': marker[0].astimezone(timezone.utc).isoformat()}


def fetch_snapshot():
    if not allowed_runtime():
        raise RadioReadError('contexto_nao_autorizado')
    try:
        catalog = read_current_catalog(_now())
        from services.operational_postgres import connect_collector, _identity
        with connect_collector(read_only=True) as connection:
            with connection.cursor() as cursor:
                cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                cursor.execute("SET LOCAL statement_timeout='3s'")
                _identity(cursor)
                state = _state(cursor)
                destination = destination_status(cursor, catalog.payload)
        return prepare_snapshot(catalog, state, destination, _now())
    except RadioReadError:
        raise
    except Exception:
        raise RadioReadError('falha_na_leitura') from None


def refresh():
    global _snapshot, _loaded_at
    snapshot = None
    if enabled():
        try:
            snapshot = fetch_snapshot()
            if not enabled():
                snapshot = None
        except Exception:
            snapshot = None
    with _lock:
        _snapshot = snapshot
        _loaded_at = monotonic() if snapshot is not None else None
    return snapshot is not None


def lookup(record, *, controller, site):
    if not allowed_runtime() or not isinstance(record, dict):
        return None
    with _lock:
        if _loaded_at is None:
            return None
    if not enabled():
        return None
    try:
        if (not isinstance(site, str) or not site or site != site.strip() or record.get('site_id') != site
                or record.get('ativo') is False or record.get('em_manutencao') is True
                or record.get('status') in {'maintenance', 'inativo', 'inactive', 'disabled'}):
            return None
        endpoint = _controller({'host': controller.get('ip'), 'porta': controller.get('porta')})
        mac = _mac(record.get('mac'))
        with _lock:
            age = monotonic() - _loaded_at if _loaded_at is not None else None
            if age is None or not 0 <= age <= SNAPSHOT_TTL_SECONDS or _snapshot is None:
                return None
            if endpoint != _snapshot['controller']:
                return None
            expected = deepcopy(_snapshot['aps'].get((endpoint['id'], mac)))
        if expected is None or expected['site_id'] != site:
            return None
        # Validate the native receipt and field states; never project the name-based legacy RF view.
        native = {'controller': controller, 'timestamp': _now().isoformat(),
                  'sites': [{'id': site, 'coletado_em': record.get('coletado_em'), 'coleta_aps_confirmada': True}],
                  'aps': [{key: record.get(key) for key in ('mac', 'site_id', 'coletado_em', 'radios_nativos')}]}
        candidate = capture_payload(_encode(native), _now())['aps'][0]
        return expected if candidate == expected else None
    except Exception:
        return None
