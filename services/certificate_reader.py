"""Optional legacy certificate metadata reads; collection and cryptographic trust are excluded."""

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
from time import monotonic

from scripts.database.audit_certificate_postgres import compare_rows, read_rows
from scripts.database.import_certificate_catalog import build_certificate_catalog
from scripts.database.audit_certificate_sources import ALIASES

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-certificates-read.json'
SOURCE_PATH = ROOT / 'certificate_disk_report_acrab.json'
STATUS_PATH = ROOT / 'output/certificates_postgres_read_status.json'
READ_SURFACES = ('validade_certificados',)
FAILURE_CODES = frozenset({'contexto_nao_autorizado', 'conteudo_divergente', 'falha_na_leitura'})
FALLBACK_REASONS = frozenset({'snapshot_indisponivel', 'conteudo_divergente'})
REFRESH_SECONDS = 5
SNAPSHOT_TTL_SECONDS = 10
_snapshot = None
_loaded_at = None
_lock = threading.Lock()
_startup_lock = threading.Lock()
_worker = None
_surfaces = {}
_started_at = datetime.now(timezone.utc).isoformat()


class CertificateReadError(ValueError):
    def __init__(self, code):
        self.code = code if code in FAILURE_CODES else 'falha_na_leitura'
        super().__init__('Metadados SQL de certificados nao confirmados; relatorio local preservado.')


def allowed_runtime():
    return (os.environ.get('COMPUTERNAME', '').upper() == 'RIGEL'
            and os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() == 'production')


def enabled():
    if not allowed_runtime():
        return False
    if _primary_or_invalid():
        return False
    try:
        value = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'))
        return isinstance(value, dict) and value.get('enabled') is True
    except (OSError, ValueError):
        return False


def _primary_or_invalid():
    from services import certificate_report_storage
    from services.certificate_report_repository import CertificateReportError
    try:
        return certificate_report_storage.enabled()
    except CertificateReportError:
        return True


def prepare_snapshot(raw, source, rows):
    catalog = build_certificate_catalog(raw)
    if not compare_rows(catalog, source, rows, datetime.now(timezone.utc))['conteudo_integral_confere']:
        raise CertificateReadError('conteudo_divergente')
    return tuple(sorted((tuple(row) for row in rows), key=lambda row: row[0]))


def fetch_snapshot():
    if not allowed_runtime():
        raise CertificateReadError('contexto_nao_autorizado')
    if _primary_or_invalid():
        raise CertificateReadError('falha_na_leitura')
    try:
        raw = SOURCE_PATH.read_bytes()
        from services.operational_postgres import connect_collector
        with connect_collector(read_only=True) as connection:
            source, rows = read_rows(connection)
        snapshot = prepare_snapshot(raw, source, rows)
        if SOURCE_PATH.read_bytes() != raw:
            raise CertificateReadError('conteudo_divergente')
        return snapshot
    except CertificateReadError:
        raise
    except Exception:
        raise CertificateReadError('falha_na_leitura') from None


def read_audit_snapshot():
    with _lock:
        return {'desde_inicio_processo_em_utc': _started_at, 'por_superficie': deepcopy(_surfaces),
                'contagens_sao_payloads_nao_certificados_unicos': True}


def _publish_status(mode, diagnostic, *, primary=None):
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=STATUS_PATH.parent, prefix='.certificates-read-', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            status = {'modo': mode, 'consultado_em_utc': datetime.now(timezone.utc).isoformat(),
                      'diagnostico': diagnostic if diagnostic in FAILURE_CODES else None,
                      'leituras_observadas': read_audit_snapshot()}
            if primary is not None:
                status.update(primary)
                status['leituras_observadas'] = {
                    'desde_inicio_processo_em_utc': _started_at, 'por_superficie': {}}
            json.dump(status, stream, allow_nan=False)
        os.replace(temporary, STATUS_PATH)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def refresh(logger=None):
    global _snapshot, _loaded_at
    from services import certificate_report_storage
    from services.certificate_report_repository import CertificateReportError
    try:
        if certificate_report_storage.enabled():
            return _refresh_primary(logger)
    except CertificateReportError:
        return _refresh_primary(logger, invalid_config=True) if allowed_runtime() else False
    snapshot, diagnostic = None, None
    if enabled():
        try:
            snapshot = fetch_snapshot()
            if not enabled():
                snapshot = None
        except Exception as exc:
            diagnostic = exc.code if isinstance(exc, CertificateReadError) else 'falha_na_leitura'
    with _lock:
        _snapshot, _loaded_at = snapshot, monotonic() if snapshot is not None else None
    if allowed_runtime() and (snapshot is not None or diagnostic or STATUS_PATH.exists()):
        try:
            _publish_status('leitura_preparada' if snapshot is not None else
                            'indisponivel' if diagnostic else 'desabilitado', diagnostic)
        except Exception:
            if logger:
                logger.warning('Telemetria SQL de certificados indisponivel; relatorio local preservado.')
    return snapshot is not None


def _refresh_primary(logger=None, *, invalid_config=False):
    global _snapshot, _loaded_at
    from services import certificate_report_storage
    data = {'backend': 'postgresql_exclusivo', 'fallback_local_permitido': False,
            'registros_confirmados': None, 'revisao': None, 'relatorio_persistido_em': None}
    diagnostic = None
    with _lock:
        _snapshot, _loaded_at = None, None
    try:
        if invalid_config or not allowed_runtime():
            raise CertificateReadError('falha_na_leitura')
        snapshot = certificate_report_storage.read(SOURCE_PATH)
        data.update(registros_confirmados=len(snapshot.payload) if isinstance(snapshot.payload, list) else 1,
                    revisao=snapshot.revision, relatorio_persistido_em=snapshot.stored_at.isoformat())
    except Exception:
        diagnostic = 'falha_na_leitura'
    if allowed_runtime():
        try:
            _publish_status('persistencia_sql_preparada' if diagnostic is None else 'indisponivel',
                            diagnostic, primary=data)
        except Exception:
            if logger:
                logger.warning('Telemetria primaria de certificados indisponivel.')
    return diagnostic is None


def project_payload(payload, *, audit_surface):
    if audit_surface not in READ_SURFACES:
        raise ValueError('Superficie de certificados desconhecida.')
    result = deepcopy(payload)
    active = enabled()
    with _lock:
        age = monotonic() - _loaded_at if _loaded_at is not None else None
        snapshot = deepcopy(_snapshot) if active and age is not None and 0 <= age <= SNAPSHOT_TTL_SECONDS else None
    reason = 'snapshot_indisponivel' if snapshot is None else None
    if snapshot is not None:
        try:
            catalog = build_certificate_catalog(json.dumps(payload, ensure_ascii=True, allow_nan=False).encode())
            if catalog.rows != snapshot:
                raise ValueError()
            records = [result] if isinstance(result, dict) else result
            for item, row in zip(records, snapshot):
                values = dict(zip(ALIASES, (row[1], row[3], row[4], row[5])))
                for field, aliases in ALIASES.items():
                    for alias in aliases:
                        # Preserve source spelling/whitespace and null aliases exactly.
                        if alias in item and item[alias] == values[field]:
                            item[alias] = values[field]
        except Exception:
            result, reason = deepcopy(payload), 'conteudo_divergente'
    if active:
        with _lock:
            entry = _surfaces.setdefault(audit_surface, {'fontes': {'postgresql': 0, 'cache_local': 0},
                                                        'fallbacks_por_motivo': {}, 'ultima_projecao_em_utc': None})
            entry['fontes']['postgresql' if reason is None else 'cache_local'] += 1
            if reason:
                entry['fallbacks_por_motivo'][reason] = entry['fallbacks_por_motivo'].get(reason, 0) + 1
            entry['ultima_projecao_em_utc'] = datetime.now(timezone.utc).isoformat()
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

        _worker = threading.Thread(target=run, name='certificates-sql-reader', daemon=True)
        _worker.start()
        return _worker
