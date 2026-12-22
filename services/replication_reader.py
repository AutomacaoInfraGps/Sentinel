"""Opt-in declared AD evidence reader. No AD calls, inferred sections or health assertions."""

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
from time import monotonic
from zoneinfo import ZoneInfo

from scripts.database.audit_replication_postgres import _aware, _errors, _index, _present, compare_rows, read_rows
from scripts.database.import_replication_catalog import TOTALS, ReplicationCatalog, build_replication_catalog, catalog_digest
from services.operational_replication import CONFIG_PATH as SYNC_CONFIG_PATH, SOURCE_PATH, POLL_SECONDS, prepare_replication_snapshot

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-replication-read.json'
STATUS_PATH = ROOT / 'output/replication_postgres_read_status.json'
READ_SURFACES = ('replicacao', 'resumo_publico')
FAILURE_CODES = frozenset({'contexto_nao_autorizado', 'configuracao_invalida', 'conteudo_divergente',
                           'marcador_divergente', 'sincronizacao_expirada', 'falha_na_leitura'})
FALLBACK_REASONS = frozenset({'snapshot_indisponivel', 'formato_nao_suportado', 'conteudo_ou_publicacao_divergente'})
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


class ReplicationReadError(ValueError):
    def __init__(self, code):
        self.code = code if code in FAILURE_CODES else 'falha_na_leitura'
        super().__init__('Evidencia SQL nao confirmada; cache local preservado.')


def _now():
    return datetime.now(timezone.utc)


def allowed_runtime():
    return (os.environ.get('COMPUTERNAME', '').upper() == 'RIGEL'
            and os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() == 'production')


def enabled():
    if not allowed_runtime():
        return False
    from services.replication_report_storage import legacy_allowed
    if not legacy_allowed():
        return False
    try:
        value = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'))
        return isinstance(value, dict) and value.get('enabled') is True
    except (OSError, ValueError):
        return False


def prepare_snapshot(source, rows, errors, marker, source_timezone, now):
    if not _aware(now) or not isinstance(source_timezone, str) or not source_timezone:
        raise ReplicationReadError('configuracao_invalida')
    if source is None or len(source) != 6 or source[2] != source_timezone:
        raise ReplicationReadError('configuracao_invalida')
    if marker is None or len(marker) != 3 or not _aware(marker[0]) or marker[0] > now:
        raise ReplicationReadError('marcador_divergente')
    if (now - marker[0]).total_seconds() > SYNC_TTL_SECONDS:
        raise ReplicationReadError('sincronizacao_expirada')
    active, _ = _present(rows, 13)
    active_errors, _ = _present(errors, 2)
    zone = ZoneInfo(source_timezone)
    indexed = _index(active, zone)
    normalized_rows = []
    for row in sorted(indexed.values(), key=lambda value: value[0]):
        normalized_rows.append((*row[:11], row[11].astimezone(timezone.utc) if row[11] else None, row[12]))
    ordered_rows = tuple(normalized_rows)
    ordered_errors = tuple(sorted(_errors(active_errors).values()))
    if (not ordered_rows or [row[0] for row in ordered_rows] != list(range(1, len(ordered_rows) + 1))
            or [row[0] for row in ordered_errors] != list(range(1, len(ordered_errors) + 1))):
        raise ReplicationReadError('conteudo_divergente')
    if not _aware(source[4]) or not isinstance(source[5], dict):
        raise ReplicationReadError('conteudo_divergente')
    publication = source[4].astimezone(timezone.utc)
    totals = tuple((name, source[5][name]) for name in TOTALS)
    digest = catalog_digest(source[0], source_timezone, source[3], publication, totals, ordered_rows, ordered_errors)
    if digest != source[1]:
        raise ReplicationReadError('conteudo_divergente')
    catalog = ReplicationCatalog(digest, source[0], source_timezone, source[3], publication,
                                 totals, ordered_rows, ordered_errors)
    snapshot = prepare_replication_snapshot(catalog, SOURCE_PATH, now)
    if not compare_rows(snapshot, source, rows, errors, marker)['conteudo_publicado_confere_com_sql']:
        raise ReplicationReadError('conteudo_divergente')
    return catalog


def fetch_snapshot():
    if not allowed_runtime():
        raise ReplicationReadError('contexto_nao_autorizado')
    from services.replication_report_storage import legacy_allowed
    if not legacy_allowed():
        raise ReplicationReadError('configuracao_invalida')
    try:
        config = json.loads(SYNC_CONFIG_PATH.read_text(encoding='utf-8-sig'))
        source_timezone = config.get('source_timezone') if isinstance(config, dict) else None
        if not isinstance(source_timezone, str) or not source_timezone:
            raise ReplicationReadError('configuracao_invalida')
        from services.operational_postgres import connect_collector
        with connect_collector(read_only=True) as connection:
            state = read_rows(connection)
        return prepare_snapshot(*state, source_timezone, _now())
    except ReplicationReadError:
        raise
    except Exception:
        raise ReplicationReadError('falha_na_leitura') from None


def read_audit_snapshot():
    with _lock:
        return {'desde_inicio_processo_em_utc': _started_at, 'por_superficie': deepcopy(_surfaces),
                'escopo': 'replicacao_ad_declarada', 'publicacao_nao_comprova_coleta_ad': True,
                'contagens_sao_payloads_nao_controladores': True}


def _publish_status(mode, diagnostic, *, primary=None):
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=STATUS_PATH.parent, prefix='.replication-read-', suffix='.tmp')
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
    from services import replication_report_storage as storage
    from services.replication_report_repository import ReplicationReportError
    try:
        if storage.enabled():
            return _refresh_primary(logger)
    except ReplicationReportError:
        return _refresh_primary(logger, invalid_config=True) if allowed_runtime() else False
    snapshot, diagnostic = None, None
    if enabled():
        try:
            snapshot = fetch_snapshot()
            if not enabled():
                snapshot = None
        except Exception as exc:
            diagnostic = exc.code if isinstance(exc, ReplicationReadError) else 'falha_na_leitura'
    with _lock:
        _snapshot, _loaded_at = snapshot, monotonic() if snapshot is not None else None
    if allowed_runtime() and (snapshot is not None or diagnostic or STATUS_PATH.exists()):
        try:
            _publish_status('leitura_preparada' if snapshot is not None else
                            'indisponivel' if diagnostic else 'desabilitado', diagnostic)
        except Exception:
            if logger:
                logger.warning('Telemetria SQL de replicacao indisponivel; cache local preservado.')
    return snapshot is not None


def _refresh_primary(logger=None, *, invalid_config=False):
    global _snapshot, _loaded_at
    from services import replication_report_storage as storage
    data = {'backend': 'postgresql_exclusivo', 'fallback_local_permitido': False,
            'registros_confirmados': None, 'registros_por_fonte': None,
            'revisao': None, 'relatorio_persistido_em': None}
    diagnostic = None
    with _lock:
        _snapshot, _loaded_at = None, None
    try:
        if invalid_config or not allowed_runtime():
            raise ReplicationReadError('falha_na_leitura')
        snapshot = storage.read()
        counts = storage.primary_counts(snapshot.payload)
        data.update(registros_confirmados=sum(value for value in counts.values() if value is not None),
                    registros_por_fonte=counts, revisao=snapshot.revision,
                    relatorio_persistido_em=snapshot.stored_at.isoformat())
    except Exception:
        diagnostic = 'falha_na_leitura'
    if allowed_runtime():
        try:
            _publish_status('persistencia_sql_preparada' if diagnostic is None else 'indisponivel',
                            diagnostic, primary=data)
        except Exception:
            if logger:
                logger.warning('Telemetria primaria de replicacao indisponivel.')
    return diagnostic is None


def _catalog():
    with _lock:
        if _loaded_at is None:
            return None
    if not enabled():
        return None
    with _lock:
        age = monotonic() - _loaded_at if _loaded_at is not None else None
        return deepcopy(_snapshot) if age is not None and 0 <= age <= SNAPSHOT_TTL_SECONDS else None


def project_payload(payload, *, audit_surface):
    if audit_surface not in READ_SURFACES:
        raise ValueError('Superficie de replicacao desconhecida.')
    result = deepcopy(payload)
    catalog = _catalog()
    reason = None
    if catalog is None:
        reason = 'snapshot_indisponivel'
    else:
        try:
            native = build_replication_catalog(json.dumps(payload, ensure_ascii=True).encode(), catalog.source_timezone)
            if (native.publication_text, native.publication, native.totals, native.rows, native.errors) != (
                    catalog.publication_text, catalog.publication, catalog.totals, catalog.rows, catalog.errors):
                reason = 'conteudo_ou_publicacao_divergente'
        except Exception:
            reason = 'formato_nao_suportado'
    if reason is None:
        result['timestamp'] = catalog.publication_text
        result.update(dict(catalog.totals))
        result['erros_operacionais'] = [row[1] for row in catalog.errors]
        fields = ('nome', 'tipo', 'status', 'delta', 'parceiros', 'falhas', 'erros', 'replicacoes', 'ultima_replicacao', 'detalhes')
        positions = (1, 3, 4, 5, 6, 7, 8, 9, 10, 12)
        # Preserve empty/missing legacy representations of unknown values.
        for item, row in zip(result['servidores'], catalog.rows):
            for field, position in zip(fields, positions):
                if field in item and (row[position] is not None or item[field] is None):
                    item[field] = row[position]
    if enabled():
        with _lock:
            item = _surfaces.setdefault(audit_surface, {'fontes': {'postgresql': 0, 'cache_local': 0},
                                                      'fallbacks_por_motivo': {}, 'ultima_projecao_em_utc': None})
            item['fontes']['postgresql' if reason is None else 'cache_local'] += 1
            if reason:
                item['fallbacks_por_motivo'][reason] = item['fallbacks_por_motivo'].get(reason, 0) + 1
            item['ultima_projecao_em_utc'] = _now().isoformat()
    return result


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

        _worker = threading.Thread(target=run, name='replication-sql-reader', daemon=True)
        _worker.start()
        return _worker
