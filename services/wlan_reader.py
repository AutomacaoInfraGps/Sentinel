"""Opt-in memory validation of configured WLANs, never the merged SSID/runtime view."""

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
from time import monotonic

from scripts.database.audit_wlan_postgres import COLUMNS, SITE_FIELDS, _index, compare_rows
from scripts.database.import_ap_catalog import CONTROLLER_ID
from scripts.database.import_server_catalog import _text
from services.operational_wlan_postgres import PUBLICATION_PATH, load_wlan_publication, prepare_wlan_snapshot
from services.request_timing import timed_stage

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-wlans-read.json'
STATUS_PATH = ROOT / 'output/wlans_postgres_read_status.json'
READ_SURFACES = ('antenas', 'detalhe_regional', 'regionais', 'mapa', 'fluxo_neural', 'exportacao_fluxo_neural')
FAILURE_CODES = frozenset({'contexto_nao_autorizado', 'publicacao_futura', 'conteudo_divergente', 'falha_na_leitura'})
FALLBACK_REASONS = frozenset({'snapshot_indisponivel', 'vinculo_divergente', 'coleta_nao_confirmada',
                              'estrutura_invalida', 'coleta_divergente', 'conteudo_divergente'})
REFRESH_SECONDS = 5
SNAPSHOT_TTL_SECONDS = 10
_snapshot = None
_loaded_at = None
_lock = threading.Lock()
_startup_lock = threading.Lock()
_worker = None
_surfaces = {}
_started_at = datetime.now(timezone.utc).isoformat()


class WlanReadError(ValueError):
    def __init__(self, code):
        self.code = code if code in FAILURE_CODES else 'falha_na_leitura'
        super().__init__('Configuracao SQL de WLAN nao confirmada; fonte local preservada.')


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


def prepare_snapshot(publication, controllers, sites, rows, markers, now):
    if not isinstance(now, datetime) or now.utcoffset() is None or publication.captured_at > now:
        raise WlanReadError('publicacao_futura')
    if not compare_rows(publication, controllers, sites, rows, markers)['conteudo_publicado_confere_com_sql']:
        raise WlanReadError('conteudo_divergente')
    stored = _index(rows)
    return {'controller': publication.catalog.controller,
            'sites': {site[0]: site for site in publication.catalog.sites},
            'wlans': {row[:3]: stored[row[:3]] for row in publication.catalog.rows}}


def fetch_snapshot():
    if not allowed_runtime():
        raise WlanReadError('contexto_nao_autorizado')
    try:
        publication = load_wlan_publication(PUBLICATION_PATH)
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
                cursor.execute('SELECT ' + ','.join(COLUMNS) + ' FROM operacional.wlans_unifi')
                rows = cursor.fetchall()
                cursor.execute('SELECT controladora_id,site_id,id_origem,coletado_em,conteudo_sha256 '
                               'FROM operacional.sincronizacoes_wlans')
                markers = cursor.fetchall()
        return prepare_snapshot(publication, controllers, sites, rows, markers, _now())
    except WlanReadError:
        raise
    except Exception:
        raise WlanReadError('falha_na_leitura') from None


def read_audit_snapshot():
    with _lock:
        return {'desde_inicio_processo_em_utc': _started_at, 'por_superficie': deepcopy(_surfaces),
                'escopo': 'somente_catalogo_wlans_configuradas',
                'transmissao_e_lista_mesclada_nao_validadas': True,
                'contagens_sao_projecoes_nao_wlans_unicas': True}


def _publish_status(mode, count, diagnostic=None):
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=STATUS_PATH.parent, prefix='.wlan-read-', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump({'modo': mode, 'wlans': count, 'consultado_em_utc': _now().isoformat(),
                       'diagnostico': diagnostic if diagnostic in FAILURE_CODES else None,
                       'leituras_observadas': read_audit_snapshot()}, stream, allow_nan=False)
        os.replace(temporary, STATUS_PATH)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _clear():
    global _snapshot, _loaded_at
    with _lock:
        _snapshot, _loaded_at = None, None


def refresh(logger=None):
    global _snapshot, _loaded_at
    if not enabled():
        _clear()
        if allowed_runtime() and STATUS_PATH.exists():
            try:
                _publish_status('desabilitado', 0)
            except Exception:
                pass
        return False
    try:
        snapshot = fetch_snapshot()
        if not enabled():
            _clear()
            return False
        with _lock:
            _snapshot, _loaded_at = snapshot, monotonic()
        _publish_status('leitura_preparada', len(snapshot['wlans']))
        return True
    except Exception as exc:
        _clear()
        code = exc.code if isinstance(exc, WlanReadError) else 'falha_na_leitura'
        if logger:
            logger.warning('Validacao SQL de WLAN indisponivel; fonte local preservada. codigo=%s', code)
        try:
            _publish_status('indisponivel_fallback_local', 0, code)
        except Exception:
            pass
        return False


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
        return deepcopy(_snapshot) if age is not None and 0 <= age <= SNAPSHOT_TTL_SECONDS else None


def project_sites(sites, *, controller, regional, audit_surface):
    if audit_surface not in READ_SURFACES:
        raise ValueError('Superficie WLAN desconhecida.')
    from services import unifi_observation_storage
    if unifi_observation_storage.enabled():
        unifi_observation_storage.validate_catalog({'sites': sites}, {regional: {}})
        return deepcopy(sites)
    if not sites:
        return deepcopy(sites)
    return _project_sites(sites, controller=controller, regional=regional,
                          audit_surface=audit_surface, snapshot=_batch_snapshot())


def _project_sites(sites, *, controller, regional, audit_surface, snapshot):
    result = deepcopy(sites)
    if not result:
        return result
    counts, reasons = {'postgresql': 0, 'cache_local': 0}, {}
    for site in result:
        if not isinstance(site, dict):
            continue
        records = site.get('wlans_configuradas') or []
        count = len(records) if isinstance(records, list) else 0
        reason = None
        observations = None
        try:
            if snapshot is None:
                reason = 'snapshot_indisponivel'
            elif site.get('coleta_wlans_confirmada') is not True:
                reason = 'coleta_nao_confirmada'
            else:
                parent = snapshot['sites'].get(site.get('id'))
                if (not parent or parent[2] != regional or not isinstance(regional, str)
                        or not regional or regional != regional.strip()
                        or _text(site.get('nome'), required=True) != parent[1]
                        or site.get('regional', regional) != regional
                        or site.get('controladora_id', CONTROLLER_ID) != CONTROLLER_ID
                        or site.get('codigo_regional', regional) != regional):
                    reason = 'vinculo_divergente'
                else:
                    native = prepare_wlan_snapshot({'controller': controller, 'sites': [site]},
                                                   {'regionais': {regional: {}}}, _now())
                    if native.catalog.controller != snapshot['controller']:
                        reason = 'vinculo_divergente'
                    else:
                        observations = _index(native.catalog.rows)
        except Exception:
            reason = 'estrutura_invalida'
        if reason is not None:
            counts['cache_local'] += count
            reasons[reason] = reasons.get(reason, 0) + count
            continue
        for key, row in (observations or {}).items():
            expected = snapshot['wlans'].get(key)
            if expected == row:
                counts['postgresql'] += 1
            else:
                counts['cache_local'] += 1
                reason = 'coleta_divergente' if expected and expected[7] != row[7] else 'conteudo_divergente'
                reasons[reason] = reasons.get(reason, 0) + 1
    with _lock:
        surface = _surfaces.setdefault(audit_surface, {'fontes': {'postgresql': 0, 'cache_local': 0},
                                                     'fallbacks_por_motivo': {},
                                                     'ultima_projecao_em_utc': None})
        for name, value in counts.items():
            surface['fontes'][name] += value
        for name, value in reasons.items():
            surface['fallbacks_por_motivo'][name] = surface['fallbacks_por_motivo'].get(name, 0) + value
        surface['ultima_projecao_em_utc'] = _now().isoformat()
    return result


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

        _worker = threading.Thread(target=run, name='wlan-sql-reader', daemon=True)
        _worker.start()
        return _worker


@timed_stage('wlan_validation')
def validate_catalog(payload, regionals, resolve_regional, *, audit_surface):
    """Validate only native configuration within a caller's already authorized scope."""
    from services import unifi_observation_storage
    if unifi_observation_storage.enabled():
        return unifi_observation_storage.validate_catalog(payload, regionals)
    if not enabled() or not regionals:
        return
    batches = {}
    for site in payload.get('sites') or []:
        if not isinstance(site, dict) or str(site.get('nome') or '').strip().upper() == 'API_TESTE':
            continue
        code = resolve_regional(regionals, site.get('nome'))
        if code in regionals:
            batches.setdefault(code, []).append(site)
    if not batches:
        return
    if audit_surface not in READ_SURFACES:
        raise ValueError('Superficie WLAN desconhecida.')
    snapshot = _batch_snapshot()
    for code, sites in batches.items():
        _project_sites(sites, controller=payload.get('controller'), regional=code,
                       audit_surface=audit_surface, snapshot=snapshot)
