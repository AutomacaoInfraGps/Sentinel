"""Opt-in SLA display concordance; no workbook writes, recipient routing or email delivery."""

from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
from time import monotonic

from scripts.database.audit_sla_contacts_postgres import _active, _aware, compare_rows, read_rows
from scripts.database.import_sla_contacts import SOURCE_ID, ContactCatalog, ROLES, _text, _filled
from services.operational_sla_contacts import POLL_SECONDS, prepare_contact_snapshot

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-sla-contacts-read.json'
ENVIRONMENT_PATH = ROOT / 'environment.json'
STATUS_PATH = ROOT / 'output/sla_contacts_postgres_read_status.json'
READ_SURFACES = ('cadastro_contatos',)
FAILURE_CODES = frozenset({'contexto_nao_autorizado', 'configuracao_invalida', 'conteudo_divergente',
                           'sincronizacao_expirada', 'falha_na_leitura'})
FALLBACK_REASONS = frozenset({'snapshot_indisponivel', 'origem_divergente', 'identidade_nao_confirmada', 'conteudo_divergente'})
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


class ContactReadError(ValueError):
    def __init__(self, code):
        self.code = code if code in FAILURE_CODES else 'falha_na_leitura'
        super().__init__('Contatos SQL nao confirmados; planilha local preservada.')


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


def _source_config(config):
    path, sheet = config.get('xlsx_path'), config.get('sheet_name')
    if not isinstance(path, str) or not path.strip() or not isinstance(sheet, str) or not sheet.strip():
        raise ContactReadError('configuracao_invalida')
    source = Path(path).expanduser()
    if not source.is_absolute() or source.suffix.lower() != '.xlsx':
        raise ContactReadError('configuracao_invalida')
    return source, sheet


def prepare_snapshot(state, config, now):
    path, sheet = _source_config(config)
    source, assignments, contacts, parents, marker = state
    if (not _aware(now) or source is None or len(source) != 3 or source[0] != sheet
            or marker is None or len(marker) != 3 or not _aware(marker[0]) or marker[0] > now):
        raise ContactReadError('conteudo_divergente')
    if (now - marker[0]).total_seconds() > SYNC_TTL_SECONDS:
        raise ContactReadError('sincronizacao_expirada')
    regions, _ = _active(assignments, 5, 1)
    people, _ = _active(contacts, 4, 2)
    ordered_regions, ordered_people = tuple(sorted(regions.values())), tuple(sorted(people.values()))
    if not ordered_regions or not ordered_people:
        raise ContactReadError('conteudo_divergente')
    line_numbers = [row[4] for row in ordered_regions]
    if len(set(line_numbers)) != len(line_numbers):
        raise ContactReadError('conteudo_divergente')
    codes = tuple(sorted(row[0] for row in parents if len(row) == 2 and row[1] is True))
    canonical = (SOURCE_ID, tuple(source[1:]), sheet, codes, ordered_regions, ordered_people)
    digest = hashlib.sha256(json.dumps(canonical, ensure_ascii=True, separators=(',', ':')).encode()).hexdigest()
    catalog = ContactCatalog(digest, source[1], source[2], sheet, codes, ordered_regions, ordered_people)
    snapshot = prepare_contact_snapshot(catalog, path, marker[0])
    if not compare_rows(snapshot, *state)['conteudo_publicado_compativel_com_sql']:
        raise ContactReadError('conteudo_divergente')
    return snapshot


def fetch_snapshot():
    if not allowed_runtime():
        raise ContactReadError('contexto_nao_autorizado')
    try:
        environment = json.loads(ENVIRONMENT_PATH.read_text(encoding='utf-8-sig'))
        config = environment.get('email_contatos') or {}
        _source_config(config)
        from services.operational_postgres import connect_collector
        with connect_collector(read_only=True) as connection:
            state = read_rows(connection)
        return prepare_snapshot(state, config, _now())
    except ContactReadError:
        raise
    except Exception:
        raise ContactReadError('falha_na_leitura') from None


def read_audit_snapshot():
    with _lock:
        return {'desde_inicio_processo_em_utc': _started_at, 'por_superficie': deepcopy(_surfaces),
                'escopo': 'somente_exibicao_cadastro_contatos', 'contagens_sao_projecoes_nao_pessoas_unicas': True}


def _publish_status(mode, diagnostic):
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=STATUS_PATH.parent, prefix='.sla-contacts-read-', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump({'modo': mode, 'consultado_em_utc': _now().isoformat(),
                       'diagnostico': diagnostic if diagnostic in FAILURE_CODES else None,
                       'leituras_observadas': read_audit_snapshot()}, stream, allow_nan=False)
        os.replace(temporary, STATUS_PATH)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def refresh(logger=None):
    global _snapshot, _loaded_at
    snapshot, diagnostic = None, None
    if enabled():
        try:
            snapshot = fetch_snapshot()
            if not enabled():
                snapshot = None
        except Exception as exc:
            diagnostic = exc.code if isinstance(exc, ContactReadError) else 'falha_na_leitura'
    with _lock:
        _snapshot, _loaded_at = snapshot, monotonic() if snapshot is not None else None
    if allowed_runtime() and (snapshot is not None or diagnostic or STATUS_PATH.exists()):
        try:
            _publish_status('leitura_preparada' if snapshot is not None else
                            'indisponivel' if diagnostic else 'desabilitado', diagnostic)
        except Exception:
            if logger:
                logger.warning('Telemetria de contatos SQL indisponivel; planilha local preservada.')
    return snapshot is not None


def project_records(records, *, source_config, audit_surface):
    if audit_surface not in READ_SURFACES:
        raise ValueError('Superficie de contatos desconhecida.')
    result = deepcopy(records)
    active = enabled()
    with _lock:
        age = monotonic() - _loaded_at if _loaded_at is not None else None
        snapshot = _snapshot if active and age is not None and 0 <= age <= SNAPSHOT_TTL_SECONDS else None
    valid_source = False
    if snapshot is not None:
        try:
            path, sheet = _source_config(source_config)
            valid_source = sheet == snapshot.catalog.sheet and prepare_contact_snapshot(
                snapshot.catalog, path, snapshot.captured_at).config_hash == snapshot.config_hash
        except Exception:
            pass
    assignments = {} if snapshot is None else {row[4] - 2: row for row in snapshot.catalog.assignments}
    contacts = {} if snapshot is None else {row[:2]: row[2:] for row in snapshot.catalog.contacts}
    indices = Counter(item.get('_row_index') for item in result if isinstance(item, dict)
                      and type(item.get('_row_index')) is int)
    for item in result:
        reason, values = None, {}
        index = item.get('_row_index') if isinstance(item, dict) else None
        assignment = assignments.get(index) if type(index) is int else None
        if snapshot is None:
            reason = 'snapshot_indisponivel'
        elif not valid_source:
            reason = 'origem_divergente'
        elif (assignment is None or indices[index] != 1
              or item.get('NOME_REGIONAL') != assignment[1] or item.get('NOME_REG_FORTI') != assignment[2]):
            reason = 'identidade_nao_confirmada'
        else:
            try:
                values = {'NOME_REGIONAL': assignment[1], 'NOME_REG_FORTI': assignment[2]}
                for role, name_column, email_column in ROLES:
                    stored = contacts.get((assignment[0], role), (None, None))
                    for column, expected, limit in zip((name_column, email_column), stored, (500, 2000)):
                        original = item[column]
                        if not isinstance(original, str) or (_text(original, limit) or '') != original:
                            raise ValueError()
                        if (original if _filled(original) else None) != expected:
                            raise ValueError()
                        values[column] = original if expected is None else expected
            except Exception:
                reason = 'conteudo_divergente'
        if reason is None:
            item.update(values)
        if active:
            with _lock:
                entry = _surfaces.setdefault(audit_surface, {'fontes': {'postgresql': 0, 'cache_local': 0},
                                                            'fallbacks_por_motivo': {}, 'ultima_projecao_em_utc': None})
                entry['fontes']['postgresql' if reason is None else 'cache_local'] += 1
                if reason:
                    entry['fallbacks_por_motivo'][reason] = entry['fallbacks_por_motivo'].get(reason, 0) + 1
                entry['ultima_projecao_em_utc'] = _now().isoformat()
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

        _worker = threading.Thread(target=run, name='sla-contacts-sql-reader', daemon=True)
        _worker.start()
        return _worker
