"""Optional native RF concordance; derived interference remains local."""

from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
from time import monotonic

from scripts.database.capture_ap_radio_catalog import _controller, _encode, capture_payload, destination_status
from scripts.database.import_ap_radio_catalog import SOURCE, SOURCE_COLUMNS, TABLE_COLUMNS, build_catalog
from scripts.database.sync_ap_radio_catalog import MARKER_COLUMNS, RF_TABLES, _report, _state
from services.operational_ap_radios import POLL_SECONDS, read_confirmed_catalog
from services.unifi_radio_collection import _mac, _received_at
from services.request_timing import timed_stage

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-ap-radios-read.json'
SNAPSHOT_TTL_SECONDS = 10
REFRESH_SECONDS = 5
# Two synchronization periods plus a minute of grace, independent of memory refresh.
PUBLICATION_MAX_AGE_SECONDS = 2 * POLL_SECONDS + 60
STATUS_PATH = ROOT / 'output/ap_radios_postgres_read_status.json'
READ_SURFACES = ('antenas', 'detalhe_regional', 'regionais', 'mapa', 'fluxo_neural', 'exportacao_fluxo_neural')
FAILURE_CODES = frozenset({'contexto_nao_autorizado', 'data_invalida', 'conteudo_divergente',
                           'marcador_divergente', 'vinculos_divergentes', 'falha_na_leitura',
                           'coleta_local_posterior_ao_sql', 'coleta_local_anterior_ao_sql',
                           'coletas_nao_alinhadas', 'conflito_no_mesmo_recebimento', 'publicacao_expirada'})
_snapshot = None
_loaded_at = None
_lock = threading.Lock()
_startup_lock = threading.Lock()
_worker = None
_surfaces = {}
_started_at = datetime.now(timezone.utc).isoformat()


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


def _divergence_code(catalog, active, now):
    """Explain a rejected comparison; differing receipts never authorize adoption."""
    incoming = {row[:3]: row for row in catalog.rows[RF_TABLES[0]]}
    stored = {row[:3]: row for row in active[RF_TABLES[0]]}
    if set(incoming) != set(stored):
        return 'conteudo_divergente'
    if any(row[:3] not in stored for table in RF_TABLES[1:] for row in active[table]):
        return 'conteudo_divergente'
    directions = set()
    for key, row in incoming.items():
        old = stored[key]
        if row[3] != old[3]:
            return 'vinculos_divergentes'
        if (not isinstance(old[4], datetime) or old[4].utcoffset() is None or old[4] > now):
            return 'data_invalida'
        if row[4] == old[4]:
            if any(not _same(tuple(value for value in catalog.rows[table] if value[:3] == key),
                             tuple(value for value in active[table] if value[:3] == key))
                   for table in RF_TABLES):
                return 'conflito_no_mesmo_recebimento'
        else:
            directions.add('posterior' if row[4] > old[4] else 'anterior')
    if len(directions) == 1:
        return 'coleta_local_' + next(iter(directions)) + '_ao_sql'
    return 'coletas_nao_alinhadas' if directions else 'conteudo_divergente'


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
    if max((now - marker[0]).total_seconds(), (now - source[5]).total_seconds()) > PUBLICATION_MAX_AGE_SECONDS:
        raise RadioReadError('publicacao_expirada')
    active_tables = {}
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
        active_tables[table] = tuple(sorted(active))
    if any(not _same(active_tables[table], catalog.rows[table]) for table in RF_TABLES):
        raise RadioReadError(_divergence_code(catalog, active_tables, now))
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
        catalog = read_confirmed_catalog()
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


def refresh(logger=None):
    global _snapshot, _loaded_at
    snapshot = None
    diagnostic = None
    if enabled():
        try:
            snapshot = fetch_snapshot()
            if not enabled():
                snapshot = None
        except Exception as exc:
            diagnostic = exc.code if isinstance(exc, RadioReadError) else 'falha_na_leitura'
    with _lock:
        _snapshot = snapshot
        _loaded_at = monotonic() if snapshot is not None else None
    if allowed_runtime() and (snapshot is not None or diagnostic or STATUS_PATH.exists()):
        try:
            _publish_status('leitura_preparada' if snapshot is not None else
                            'indisponivel' if diagnostic else 'desabilitado', diagnostic)
        except Exception:
            if logger:
                logger.warning('Telemetria RF SQL indisponivel; evidencia local preservada.')
    return snapshot is not None


def _batch_snapshot():
    if not allowed_runtime():
        return None
    with _lock:
        if _loaded_at is None:
            return None
    if not enabled():
        return None
    with _lock:
        age = monotonic() - _loaded_at if _loaded_at is not None else None
        # Publicacoes sao substituidas pelo worker, nunca alteradas in-place.
        return _snapshot if age is not None and 0 <= age <= SNAPSHOT_TTL_SECONDS else None


def lookup(record, *, controller, site):
    if not isinstance(record, dict):
        return None
    return _lookup(record, controller=controller, site=site, snapshot=_batch_snapshot())


def _lookup(record, *, controller, site, snapshot):
    if snapshot is None:
        return None
    try:
        if (not isinstance(site, str) or not site or site != site.strip() or record.get('site_id') != site
                or record.get('ativo') is False or record.get('em_manutencao') is True
                or record.get('status') in {'maintenance', 'inativo', 'inactive', 'disabled'}):
            return None
        endpoint = _controller({'host': controller.get('ip'), 'porta': controller.get('porta')})
        mac = _mac(record.get('mac'))
        if endpoint != snapshot['controller']:
            return None
        expected = deepcopy(snapshot['aps'].get((endpoint['id'], mac)))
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


def read_audit_snapshot():
    with _lock:
        return {'desde_inicio_processo_em_utc': _started_at, 'por_superficie': deepcopy(_surfaces),
                'escopo': 'somente_evidencia_rf_nativa', 'interferencia_derivada_nao_validada': True,
                'contagens_sao_validacoes_nao_aps_unicos': True}


def _publish_status(mode, diagnostic):
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=STATUS_PATH.parent, prefix='.rf-read-', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump({'modo': mode, 'consultado_em_utc': _now().isoformat(),
                       'diagnostico': diagnostic if diagnostic in FAILURE_CODES else None,
                       'leituras_observadas': read_audit_snapshot()}, stream, allow_nan=False)
        os.replace(temporary, STATUS_PATH)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def start_reader(logger=None):
    global _worker
    if not allowed_runtime():
        return None
    from services import unifi_observation_storage
    if unifi_observation_storage.enabled():
        return None
    with _startup_lock:
        if _worker is not None and _worker.is_alive():
            return _worker

        def run():
            while True:
                refresh(logger)
                threading.Event().wait(REFRESH_SECONDS)

        _worker = threading.Thread(target=run, name='ap-radio-sql-reader', daemon=True)
        _worker.start()
        return _worker


@timed_stage('radio_validation')
def validate_catalog(payload, regionals, resolve_regional, *, audit_surface):
    """Validate native records only in an already authorized, explicitly bound scope."""
    if audit_surface not in READ_SURFACES:
        raise ValueError('Superficie RF desconhecida.')
    from services import unifi_observation_storage
    if unifi_observation_storage.enabled():
        return unifi_observation_storage.validate_catalog(payload, regionals)
    if not enabled() or not regionals or not isinstance(payload, dict):
        return
    sites = {}
    for site in payload.get('sites') or []:
        if (not isinstance(site, dict) or site.get('coleta_aps_confirmada') is not True
                or str(site.get('nome') or '').strip().upper() == 'API_TESTE'):
            continue
        code = resolve_regional(regionals, site.get('nome'))
        parent = regionals.get(code)
        if (code in regionals and isinstance(parent, dict) and parent.get('ativo') is not False
                and parent.get('em_manutencao') is not True
                and parent.get('status') not in {'maintenance', 'inativo'}
                and site.get('regional', code) == code and site.get('codigo_regional', code) == code):
            sites.setdefault(site.get('id'), []).append((site, code))
    counts = {'postgresql': 0, 'cache_local': 0}
    identities = Counter(_mac(ap.get('mac')) for ap in payload.get('aps') or [] if isinstance(ap, dict))
    snapshot = _batch_snapshot() if sites else None
    for ap in payload.get('aps') or []:
        if not isinstance(ap, dict) or len(sites.get(ap.get('site_id'), [])) != 1:
            continue
        site, code = sites[ap['site_id']][0]
        if (resolve_regional(regionals, ap.get('site')) != code
                or ap.get('codigo_regional', code) != code or ap.get('regional', code) != code):
            continue
        mac = _mac(ap.get('mac'))
        if mac is None or identities[mac] != 1:
            continue
        confirmed = (_received_at(site.get('coletado_em')) is not None
                     and _received_at(site.get('coletado_em')) == _received_at(ap.get('coletado_em')))
        match = _lookup(ap, controller=payload.get('controller'), site=ap['site_id'], snapshot=snapshot) if confirmed else None
        counts['postgresql' if match is not None else 'cache_local'] += 1
    if sum(counts.values()):
        with _lock:
            surface = _surfaces.setdefault(audit_surface, {'fontes': {'postgresql': 0, 'cache_local': 0},
                                                         'ultima_validacao_em_utc': None})
            for name, count in counts.items():
                surface['fontes'][name] += count
            surface['ultima_validacao_em_utc'] = _now().isoformat()
