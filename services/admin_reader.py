"""Opt-in admin evidence reader; no approvals, device calls or expanded visibility."""

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
from time import monotonic
from zoneinfo import ZoneInfo

from scripts.database.audit_admin_postgres import _active, _aware, compare_rows, read_rows
from scripts.database.import_admin_catalog import _accounts, _flag, _identifier
from scripts.database.import_firewall_cache import _observation
from scripts.database.import_server_catalog import _text
from services.operational_admins import POLL_SECONDS, read_current_snapshot

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-admins-read.json'
STATUS_PATH = ROOT / 'output/admins_postgres_read_status.json'
READ_SURFACES = ('admin_logins', 'notificacoes_centrais', 'origem_mapa')
FAILURE_CODES = frozenset({'contexto_nao_autorizado', 'conteudo_divergente',
                           'marcador_divergente', 'sincronizacao_expirada', 'falha_na_leitura'})
FALLBACK_REASONS = frozenset({'snapshot_indisponivel', 'formato_nao_suportado',
                            'conteudo_ou_publicacao_divergente', 'baseline_divergente'})
REFRESH_SECONDS = 5
SNAPSHOT_TTL_SECONDS = 10
SYNC_TTL_SECONDS = 2 * POLL_SECONDS + 60
_snapshot = None
_loaded_at = None
_lock = threading.Lock()
_startup_lock = threading.Lock()
_worker = None
_surfaces = {}
_started_at = datetime.now(timezone.utc).isoformat()


class AdminReadError(ValueError):
    def __init__(self, code):
        self.code = code if code in FAILURE_CODES else 'falha_na_leitura'
        super().__init__('Evidencia administrativa SQL nao confirmada; cache local preservado.')


def _now():
    return datetime.now(timezone.utc)


def allowed_runtime():
    return (os.environ.get('COMPUTERNAME', '').upper() == 'RIGEL'
            and os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() == 'production')


def enabled():
    from services import admin_observation_storage
    if admin_observation_storage.enabled():
        return False
    if not allowed_runtime():
        return False
    try:
        value = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'))
        return isinstance(value, dict) and value.get('enabled') is True
    except (OSError, ValueError):
        return False


def prepare_snapshot(native, state, now):
    if not _aware(now):
        raise AdminReadError('falha_na_leitura')
    marker = state[-1]
    if marker is None or len(marker) != 3 or not _aware(marker[0]) or marker[0] > now:
        raise AdminReadError('marcador_divergente')
    if (now - marker[0]).total_seconds() > SYNC_TTL_SECONDS:
        raise AdminReadError('sincronizacao_expirada')
    if not compare_rows(replace(native, captured_at=now), *state)['conteudo_publicado_compativel_com_sql']:
        raise AdminReadError('conteudo_divergente')
    devices, _ = _active(state[1], 13, 1)
    observed, _ = _active(state[2], 3, 2)
    approved, _ = _active(state[3], 2, 2)
    differences, _ = _active(state[4], 3, 3)
    catalog = native.catalog
    # Retained SQL accounts/dates never fill absent evidence in the current cache.
    rows = tuple((*devices[(row[0],)][:12], row[12]) for row in catalog.devices)
    return replace(catalog, devices=rows,
                   observed=tuple(observed[row[:2]] for row in catalog.observed),
                   approved=tuple(approved[row] for row in catalog.approved),
                   differences=tuple(differences[row] for row in catalog.differences))


def fetch_snapshot():
    from services import admin_observation_storage
    if admin_observation_storage.enabled():
        raise AdminReadError('contexto_nao_autorizado')
    if not allowed_runtime():
        raise AdminReadError('contexto_nao_autorizado')
    try:
        native = read_current_snapshot()
        from services.operational_postgres import connect_collector
        with connect_collector(read_only=True) as connection:
            state = read_rows(connection)
        return prepare_snapshot(native, state, _now())
    except AdminReadError:
        raise
    except Exception:
        raise AdminReadError('falha_na_leitura') from None


def read_audit_snapshot():
    with _lock:
        return {'desde_inicio_processo_em_utc': _started_at, 'por_superficie': deepcopy(_surfaces),
                'escopo': 'evidencia_admins_e_baseline_separadas', 'contagens_sao_payloads_nao_contas': True}


def _publish_status(mode, diagnostic, *, primary=None):
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=STATUS_PATH.parent, prefix='.admins-read-', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump({'modo': mode, 'consultado_em_utc': _now().isoformat(),
                       'diagnostico': diagnostic if diagnostic in FAILURE_CODES else None,
                       'leituras_observadas': read_audit_snapshot() if primary is None else {
                           'desde_inicio_processo_em_utc': _started_at, 'por_superficie': {}},
                       **(primary or {})}, stream, allow_nan=False)
        os.replace(temporary, STATUS_PATH)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def refresh(logger=None):
    global _snapshot, _loaded_at
    from services import admin_observation_storage as storage
    from services.admin_observation_repository import AdminObservationError
    try:
        if storage.enabled():
            return _refresh_primary(logger)
    except AdminObservationError:
        return _refresh_primary(logger, invalid_config=True) if allowed_runtime() else False
    snapshot, diagnostic = None, None
    if enabled():
        try:
            snapshot = fetch_snapshot()
            if not enabled():
                snapshot = None
        except Exception as exc:
            diagnostic = exc.code if isinstance(exc, AdminReadError) else 'falha_na_leitura'
    with _lock:
        _snapshot, _loaded_at = snapshot, monotonic() if snapshot is not None else None
    if allowed_runtime() and (snapshot is not None or diagnostic or STATUS_PATH.exists()):
        try:
            _publish_status('leitura_preparada' if snapshot is not None else
                            'indisponivel' if diagnostic else 'desabilitado', diagnostic)
        except Exception:
            if logger:
                logger.warning('Telemetria administrativa SQL indisponivel; cache local preservado.')
    return snapshot is not None


def _refresh_primary(logger=None, *, invalid_config=False):
    global _snapshot, _loaded_at
    from services import admin_observation_storage as storage
    data = {'backend': 'postgresql_exclusivo', 'fallback_local_permitido': False,
            'contagens_observadas': None, 'revisao': None, 'relatorio_persistido_em': None}
    diagnostic = None
    with _lock:
        _snapshot, _loaded_at = None, None
    try:
        if invalid_config or not allowed_runtime():
            raise AdminReadError('falha_na_leitura')
        snapshot = storage.read(storage.SOURCE_PATH)
        counts = storage.primary_counts(snapshot.payload)
        data.update(contagens_observadas=counts, revisao=snapshot.revision,
                    relatorio_persistido_em=snapshot.stored_at.isoformat())
    except Exception:
        diagnostic = 'falha_na_leitura'
    if allowed_runtime():
        try:
            _publish_status('persistencia_sql_preparada' if diagnostic is None else 'indisponivel',
                            diagnostic, primary=data)
        except Exception:
            if logger:
                logger.warning('Telemetria primaria do Monitor de Admins indisponivel.')
    return diagnostic is None


def _catalog():
    if not enabled():
        return None
    with _lock:
        age = monotonic() - _loaded_at if _loaded_at is not None else None
        return deepcopy(_snapshot) if age is not None and 0 <= age <= SNAPSHOT_TTL_SECONDS else None


def _cache_signature(payload, zone):
    publication = _observation(payload['atualizado_em'], zone)
    devices = payload['dispositivos']
    if publication is None or not isinstance(devices, dict) or not devices:
        raise ValueError()
    rows, observed, differences = [], [], []
    for key, device in sorted(devices.items()):
        _identifier(key)
        if not isinstance(device, dict):
            raise ValueError()
        flags = tuple(_flag(device, name) for name in ('consulta_valida', 'consulta_indisponivel',
                                                       'monitoramento_limitado', 'offline', 'sem_permissao'))
        rows.append((key, _text(device.get('nome'), required=True), device.get('tipo'), *flags,
                     _observation(device.get('ultima_coleta_valida'), zone)))
        evidence = 'consulta_valida_declarada' if flags[0] is True else 'cache_sem_confirmacao_atual'
        observed.extend((key, account, evidence) for account in _accounts(device.get('admins')))
        for field, category in (('novos', 'novo'), ('removidos', 'removido'), ('remocoes_pendentes', 'remocao_pendente')):
            differences.extend((key, account, category) for account in _accounts(device.get(field, [])))
    return publication, tuple(rows), tuple(sorted(observed)), tuple(sorted(differences))


def project_payload(payload, *, baseline=None, audit_surface):
    if audit_surface not in READ_SURFACES:
        raise ValueError('Superficie administrativa desconhecida.')
    from services import admin_observation_storage
    if admin_observation_storage.enabled():
        return deepcopy(payload), deepcopy(baseline)
    result, result_baseline = deepcopy(payload), deepcopy(baseline)
    catalog = _catalog()
    reason = None
    if catalog is None:
        reason = 'snapshot_indisponivel'
    else:
        try:
            rows = tuple((row[0], row[1], row[2], *row[7:13]) for row in catalog.devices if row[5])
            if _cache_signature(payload, ZoneInfo(catalog.source_timezone)) != (
                    catalog.published_at, rows, catalog.observed, catalog.differences):
                reason = 'conteudo_ou_publicacao_divergente'
            if reason is None and baseline is not None:
                keys = {row[0] for row in catalog.devices if row[6]}
                accounts = tuple(sorted((key, account) for key, values in baseline.items()
                                        for account in _accounts(values)))
                if set(baseline) != keys or accounts != catalog.approved:
                    reason = 'baseline_divergente'
        except Exception:
            reason = 'formato_nao_suportado'
    if reason is None:
        observations = {(key, account): account for key, account, _ in catalog.observed}
        changes = {(key, account, category): account for key, account, category in catalog.differences}
        for row in catalog.devices:
            key = row[0]
            if not row[5]:
                continue
            item = result['dispositivos'][key]
            item['nome'], item['tipo'] = row[1:3]
            item['admins'] = [observations[(key, account)] for account in item['admins']]
            for field, category in (('novos', 'novo'), ('removidos', 'removido'), ('remocoes_pendentes', 'remocao_pendente')):
                if field in item:
                    item[field] = [changes[(key, account, category)] for account in item[field]]
            for index, field in enumerate(('consulta_valida', 'consulta_indisponivel', 'monitoramento_limitado', 'offline', 'sem_permissao'), 7):
                if field in item:
                    item[field] = row[index]
        if baseline is not None:
            accounts = {(key, account): account for key, account in catalog.approved}
            result_baseline = {key: [accounts[(key, account)] for account in values] for key, values in baseline.items()}
    if enabled():
        with _lock:
            item = _surfaces.setdefault(audit_surface, {'fontes': {'postgresql': 0, 'cache_local': 0},
                                                      'fallbacks_por_motivo': {}, 'ultima_projecao_em_utc': None})
            item['fontes']['postgresql' if reason is None else 'cache_local'] += 1
            if reason:
                item['fallbacks_por_motivo'][reason] = item['fallbacks_por_motivo'].get(reason, 0) + 1
            item['ultima_projecao_em_utc'] = _now().isoformat()
    return result, result_baseline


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

        _worker = threading.Thread(target=run, name='admins-sql-reader', daemon=True)
        _worker.start()
        return _worker
