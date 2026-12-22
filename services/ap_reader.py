"""Opt-in UniFi AP memory reader; requests never open SQL or run collectors."""

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
import tempfile
from pathlib import Path
import threading
from time import monotonic

from scripts.database.audit_ap_postgres import AP_COLUMNS, SITE_FIELDS, _index, compare_rows
from scripts.database.audit_ap_sources import _mac
from scripts.database.import_ap_catalog import CONTROLLER_ID, build_ap_catalog
from scripts.database.import_server_catalog import _text
from services.operational_ap_postgres import NATIVE_FIELDS, PUBLICATION_PATH, load_ap_publication
from services.request_timing import timed_stage


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-aps-read.json'
STATUS_PATH = ROOT / 'output/aps_postgres_read_status.json'
REFRESH_SECONDS = 5
SNAPSHOT_TTL_SECONDS = 10
READ_SURFACES = ('antenas', 'detalhe_regional', 'regionais', 'notificacoes',
                 'mapa', 'fluxo_neural', 'exportacao_fluxo_neural')
_snapshot = {}
_loaded_at = None
_lock = threading.Lock()
_startup_lock = threading.Lock()
_worker = None
_read_counts = {'postgresql': 0, 'cache_local': 0}
_last_projection = None
_surface_reads = {}
_fallback_diagnostics = {}
_started_at = datetime.now(timezone.utc).isoformat()
FAILURE_CODES = frozenset({
    'contexto_nao_autorizado', 'data_invalida', 'publicacao_futura', 'estrutura_invalida',
    'conteudo_divergente', 'observacao_futura', 'falha_na_leitura',
})
FALLBACK_REASONS = frozenset({
    'snapshot_indisponivel', 'controladora_ausente', 'escopo_invalido', 'status_protegido',
    'coleta_nao_confirmada', 'mac_invalido', 'identidade_fora_da_publicacao', 'vinculo_divergente',
    'controladora_divergente', 'horario_ausente_ou_futuro', 'estrutura_invalida',
    'coleta_operacional_anterior_ao_sql', 'coleta_operacional_posterior_ao_sql',
    'conteudo_divergente_na_mesma_coleta',
})
DIAGNOSTIC_FIELDS = frozenset(AP_COLUMNS) | {'site', 'regional', 'codigo_regional'}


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
        item.update(site_nome=site[2], codigo_regional=site[3], vinculo_regional=site[4],
                    controladora_host=publication.catalog.controller[1], controladora_porta=publication.catalog.controller[2])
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
        _publish_status('leitura_preparada', len(snapshot))
        return True
    except Exception as exc:
        _clear()
        code = exc.code if isinstance(exc, ApReadError) else 'falha_na_leitura'
        if logger is not None:
            logger.warning('Leitura SQL de antenas indisponivel; fallback local preservado. codigo=%s', code)
        try:
            _publish_status('indisponivel_fallback_local', 0, code)
        except Exception:
            pass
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


def _diagnostics_for(surface):
    item = _fallback_diagnostics.get(surface, {})
    return {name: dict(item.get(name, {})) for name in ('fallbacks_por_motivo', 'divergencias_por_campo')}


def read_audit_snapshot():
    with _lock:
        return {
            'superficie': 'antenas', 'fontes': dict(_read_counts),
            'desde_inicio_processo_em_utc': _started_at, 'ultima_projecao_em_utc': _last_projection,
            'contagens_sao_projecoes_nao_aps_unicos': True,
            **_diagnostics_for('antenas'),
            'por_superficie': {
                'antenas': {'fontes': dict(_read_counts), 'ultima_projecao_em_utc': _last_projection,
                            **_diagnostics_for('antenas')},
                **{name: {'fontes': dict(item['fontes']),
                          'ultima_projecao_em_utc': item['ultima_projecao_em_utc'], **_diagnostics_for(name)}
                   for name, item in _surface_reads.items()},
            },
        }


def _publish_status(mode, count, diagnostic=None):
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=STATUS_PATH.parent, prefix='.ap-read-', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump({'modo': mode, 'aps': count, 'consultado_em_utc': _now().isoformat(),
                       'leituras_observadas': read_audit_snapshot(),
                       'diagnostico': diagnostic if diagnostic in FAILURE_CODES else None}, stream,
                      ensure_ascii=True, allow_nan=False)
        os.replace(temporary, STATUS_PATH)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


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
        return dict(_snapshot) if age is not None and 0 <= age <= SNAPSHOT_TTL_SECONDS else None


def _project_observation(record, snapshot, controller, regional, maintenance_overlay, *, diagnostic=None):
    original = deepcopy(record)

    def fallback(reason, fields=()):
        if diagnostic is not None:
            diagnostic.update(motivo=reason, campos=tuple(sorted(set(fields) & DIAGNOSTIC_FIELDS)))
        return original, 'cache_local'

    try:
        if snapshot is None:
            return fallback('snapshot_indisponivel')
        if not isinstance(controller, dict):
            return fallback('controladora_ausente')
        if not isinstance(regional, str) or not regional.strip() or regional != regional.strip():
            return fallback('escopo_invalido')
        if (original.get('ativo') is False or original.get('em_manutencao') is True
                or original.get('ativo') is not None and type(original['ativo']) is not bool
                or original.get('status') in {'maintenance', 'inativo', 'inactive', 'disabled'}):
            return fallback('status_protegido')
        if original.get('coleta_status_confirmada') is not True:
            return fallback('coleta_nao_confirmada')
        mac = _mac(original.get('mac'))
        if mac is None:
            return fallback('mac_invalido')
        mac = ':'.join(mac[index:index + 2] for index in range(0, 12, 2))
        observation = snapshot.get((CONTROLLER_ID, mac))
        if observation is None:
            return fallback('identidade_fora_da_publicacao')
        binding = {
            'site_id': original.get('site_id') == observation['site_id'],
            'site': _text(original.get('site'), required=True) == observation['site_nome'],
            'regional': original.get('regional', regional) == regional == observation['codigo_regional'],
            'codigo_regional': original.get('codigo_regional', regional) == regional,
            'controladora_id': original.get('controladora_id', CONTROLLER_ID) == CONTROLLER_ID,
        }
        if not all(binding.values()):
            return fallback('vinculo_divergente', [key for key, matches in binding.items() if not matches])
        native = {'controller': controller, 'timestamp': _now().isoformat(),
                  'sites': [{'id': original['site_id'], 'nome': original['site']}],
                  'aps': [{key: original.get(key) for key in NATIVE_FIELDS}]}
        catalog = build_ap_catalog(json.dumps(native).encode(),
                                   json.dumps({'regionais': {regional: {}}}).encode(), 'UTC')
        if catalog.controller[:3] != (CONTROLLER_ID, observation['controladora_host'], observation['controladora_porta']):
            return fallback('controladora_divergente')
        fields = dict(zip(AP_COLUMNS, catalog.aps[0]))
        if fields['coletado_em'] is None or fields['coletado_em'] > _now():
            return fallback('horario_ausente_ou_futuro', ['coletado_em'])
        # The page replaces model codes with display names; SQL retains native model evidence.
        from services.unifi_models import nome_modelo_unifi
        if fields['modelo'] == nome_modelo_unifi(observation['modelo_codigo'] or observation['modelo']):
            fields['modelo'] = observation['modelo']
        # The page's Zabbix overlay adds False even when native UniFi had no indicator.
        if maintenance_overlay and fields['em_manutencao'] is False and observation['em_manutencao'] is None:
            fields['em_manutencao'] = None
        changed = [key for key in AP_COLUMNS if fields[key] != observation[key]]
        if changed:
            reason = 'conteudo_divergente_na_mesma_coleta'
            if fields['coletado_em'] < observation['coletado_em']:
                reason = 'coleta_operacional_anterior_ao_sql'
            elif fields['coletado_em'] > observation['coletado_em']:
                reason = 'coleta_operacional_posterior_ao_sql'
            return fallback(reason, changed)
        return original, 'postgresql'
    except (ValueError, TypeError, KeyError, AttributeError):
        return fallback('estrutura_invalida')


@timed_stage('ap_validation')
def project_records(records, *, controller, regional, audit_surface='antenas', maintenance_overlay=False):
    global _last_projection
    if audit_surface not in READ_SURFACES:
        raise ValueError('Superficie de leitura desconhecida.')
    if type(maintenance_overlay) is not bool:
        raise ValueError('Origem de manutencao invalida.')
    from services import unifi_observation_storage
    if unifi_observation_storage.enabled():
        return unifi_observation_storage.project_aps(records, controller=controller, regional=regional,
                                                    maintenance_overlay=maintenance_overlay)
    records = list(records)
    if not records:
        return []
    snapshot = _batch_snapshot()
    result, counts = [], {'postgresql': 0, 'cache_local': 0}
    reasons, differences = {}, {}
    for record in records:
        diagnostic = {}
        item, source = _project_observation(record, snapshot, controller, regional, maintenance_overlay,
                                          diagnostic=diagnostic)
        result.append(item)
        counts[source] += 1
        if source == 'cache_local':
            reason = diagnostic['motivo']
            reasons[reason] = reasons.get(reason, 0) + 1
            for field in diagnostic['campos']:
                differences[field] = differences.get(field, 0) + 1
    with _lock:
        stamp = _now().isoformat()
        if audit_surface == 'antenas':
            for source, count in counts.items():
                _read_counts[source] += count
            _last_projection = stamp
        else:
            surface = _surface_reads.setdefault(audit_surface, {
                'fontes': {'postgresql': 0, 'cache_local': 0}, 'ultima_projecao_em_utc': None,
            })
            for source, count in counts.items():
                surface['fontes'][source] += count
            surface['ultima_projecao_em_utc'] = stamp
        diagnostics = _fallback_diagnostics.setdefault(audit_surface, {
            'fallbacks_por_motivo': {}, 'divergencias_por_campo': {},
        })
        for name, values in (('fallbacks_por_motivo', reasons), ('divergencias_por_campo', differences)):
            for key, count in values.items():
                diagnostics[name][key] = diagnostics[name].get(key, 0) + count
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

        _worker = threading.Thread(target=run, name='ap-sql-reader', daemon=True)
        _worker.start()
        return _worker
