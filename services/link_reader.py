"""Opt-in link memory reader; page requests never open SQL or run collectors."""

from datetime import datetime, timezone
import json
import os
import tempfile
from pathlib import Path
import threading
from time import monotonic
from zoneinfo import ZoneInfo

from scripts.database.audit_link_postgres import FIELDS, _index, _ip, compare_rows
from scripts.database.import_link_catalog import (
    _endpoint, _identifier, _integer, _text, build_link_catalog,
)
from scripts.database.import_switch_catalog import _load
from scripts.database.import_vpn_catalog import _aware_time
from services.operational_link_postgres import (
    BASES, CATALOG_PATH, PUBLICATION_PATH, _row_digest, _snapshot as link_publication,
    load_link_publication, prepare_link_snapshot,
)
from services.operational_postgres import SOURCE_TIMEZONE


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-links-read.json'
STATUS_PATH = ROOT / 'output/links_postgres_read_status.json'
REFRESH_SECONDS = 5
SNAPSHOT_TTL_SECONDS = 10
READ_SURFACES = ('links', 'detalhe_regional', 'regionais', 'notificacoes',
                 'mapa', 'fluxo_neural', 'exportacao_fluxo_neural')
_snapshot = {}
_loaded_at = None
_lock = threading.Lock()
_startup_lock = threading.Lock()
_worker = None
_read_counts = {'postgresql': 0, 'cache_local': 0}
_last_projection = None
_surface_reads = {}
_started_at = datetime.now(timezone.utc).isoformat()
FAILURE_CODES = frozenset({
    'contexto_nao_autorizado', 'data_invalida', 'publicacao_futura', 'estrutura_invalida',
    'publicacao_divergente', 'catalogo_atual_divergente', 'observacao_invalida', 'falha_na_leitura',
})
OBSERVATION_FIELDS = ('status', 'modo_verificacao', 'sla_status', 'link_mode_status',
                      'packet_loss_percent', 'coleta_status_origem')


class LinkReadError(ValueError):
    def __init__(self, code):
        self.code = code if code in FAILURE_CODES else 'falha_na_leitura'
        super().__init__('Leitura SQL de links nao confirmada; fallback local preservado.')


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


def prepare_snapshot(publication, rows, markers, current_payload, now):
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise LinkReadError('data_invalida')
    if publication.published_at > now:
        raise LinkReadError('publicacao_futura')
    try:
        catalog = build_link_catalog(json.dumps(current_payload).encode(), SOURCE_TIMEZONE)
        has_confirmed = any(
            item.get('coleta_status_confirmada') is True
            for entry in current_payload['regionais'].values()
            for item in entry.get('links_internet_auto', []))
        confirmed = prepare_link_snapshot(current_payload, now).rows if has_confirmed else ()
        report = compare_rows(publication, rows, markers, catalog.rows, confirmed)
        database = _index([row[:-1] for row in rows if row[-1]])
    except Exception:
        raise LinkReadError('estrutura_invalida') from None
    if not report['conteudo_publicado_confere_com_sql']:
        raise LinkReadError('publicacao_divergente')
    comparison = report['comparacao_confirmados_atuais_publicacao']
    if comparison['ausentes_no_destino'] or comparison['linhas_integralmente_iguais'] != len(confirmed):
        raise LinkReadError('catalogo_atual_divergente')
    result = {}
    for current in confirmed:
        row = database[current[:2]]
        if (row[22] is None or row[21] != row[22] or row[23] is not False
                or not row[22] <= publication.published_at <= now or row[24] not in BASES):
            raise LinkReadError('observacao_invalida')
        result[current[:2]] = dict(zip(FIELDS, row))
    return result


def prepare_primary_snapshot(payload, rows, markers, now):
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise LinkReadError('data_invalida')
    try:
        publication = prepare_link_snapshot(payload, now, allow_no_observations=True)
        if publication is None:
            return {}
        report = compare_rows(publication, rows, markers,
                              [row[:-1] for row in publication.rows], publication.rows)
        comparison = report['comparacao_publicacao_banco']
        if any(comparison[field] for field in (
                'ausentes_no_destino', 'cadastro_divergente', 'origem_mais_nova',
                'sem_horario_comparavel', 'conflito_na_mesma_coleta')):
            raise LinkReadError('catalogo_atual_divergente')
        database = _index([row[:-1] for row in rows if row[-1]])
        marker_index = {tuple(row[:2]): tuple(row[2:]) for row in markers}
        selected = []
        for current in publication.rows:
            row = database[current[:2]]
            if (row[13] != current[13] or row[21] != row[22] or row[23] is not False
                    or not row[22] <= now or row[24] not in BASES
                    or marker_index.get(row[:2]) != (row[22], _row_digest(row))):
                raise LinkReadError('observacao_invalida')
            selected.append(row)
        # Reuse the native builder to validate SQL values; no publication file is written.
        candidate = link_publication(selected, {row[0] for row in selected}, now)
        canonical = prepare_link_snapshot(json.loads(candidate.artifact)['catalog'], now)
        if canonical.rows != tuple(selected):
            raise LinkReadError('estrutura_invalida')
        return {row[:2]: dict(zip(FIELDS, row)) for row in selected}
    except LinkReadError:
        raise
    except Exception:
        raise LinkReadError('estrutura_invalida') from None


def fetch_snapshot():
    if not allowed_runtime():
        raise LinkReadError('contexto_nao_autorizado')
    try:
        from services import regional_structure_storage as storage
        primary = storage.enabled()
        if primary:
            storage.require_canonical_source(CATALOG_PATH)
        else:
            publication = load_link_publication(PUBLICATION_PATH)
            current = _load(CATALOG_PATH.read_bytes())
        from services.operational_postgres import connect_collector, _identity

        with connect_collector(read_only=True) as connection:
            with connection.cursor() as cursor:
                cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                cursor.execute("SET LOCAL statement_timeout='3s'")
                _identity(cursor)
                if primary:
                    from services.regional_structure_repository import READ_SQL, _decode
                    cursor.execute(READ_SQL)
                    authority = _decode(cursor.fetchone())
                    current = authority.payload
                fields = ','.join('ip::text' if field == 'ip' else field for field in FIELDS)
                cursor.execute(f'SELECT {fields},presente_no_snapshot FROM operacional.links_internet')
                rows = cursor.fetchall()
                cursor.execute('''SELECT codigo_regional,id_origem,coletado_em,conteudo_sha256
                    FROM operacional.sincronizacoes_links''')
                markers = cursor.fetchall()
        if storage.enabled() != primary:
            raise LinkReadError('falha_na_leitura')
        if primary:
            return prepare_primary_snapshot(current, rows, markers, _now())
        return prepare_snapshot(publication, rows, markers, current, _now())
    except LinkReadError:
        raise
    except Exception:
        raise LinkReadError('falha_na_leitura') from None


def _clear():
    global _snapshot, _loaded_at
    with _lock:
        _snapshot, _loaded_at = {}, None


def read_audit_snapshot():
    with _lock:
        return {
            'superficie': 'links', 'fontes': dict(_read_counts),
            'desde_inicio_processo_em_utc': _started_at,
            'ultima_projecao_em_utc': _last_projection,
            'contagens_sao_projecoes_nao_links_unicos': True,
            'por_superficie': {
                'links': {'fontes': dict(_read_counts), 'ultima_projecao_em_utc': _last_projection},
                **{name: {'fontes': dict(item['fontes']),
                          'ultima_projecao_em_utc': item['ultima_projecao_em_utc']}
                   for name, item in _surface_reads.items()},
            },
        }


def _publish_status(mode, count, diagnostic=None):
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=STATUS_PATH.parent, prefix='.link-read-', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump({
                'modo': mode, 'links': count, 'consultado_em_utc': _now().isoformat(),
                'leitura_postgresql_habilitada': enabled(),
                'leituras_observadas': read_audit_snapshot(),
                'diagnostico': diagnostic if diagnostic in FAILURE_CODES else None,
            }, stream, ensure_ascii=True, allow_nan=False)
        os.replace(temporary, STATUS_PATH)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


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
        code = exc.code if isinstance(exc, LinkReadError) else 'falha_na_leitura'
        if logger is not None:
            logger.warning('Leitura SQL de links indisponivel; fallback local preservado. codigo=%s', code)
        try:
            _publish_status('indisponivel_fallback_local', 0, code)
        except Exception:
            pass
        return False


def _display_enabled():
    from services.http_read_snapshot import read_once
    source = (CONFIG_PATH, os.environ.get('COMPUTERNAME'), os.environ.get('SENTINEL_RUNTIME_MODE'))
    return read_once('_link_display_mode', source, enabled)


def _batch_snapshot():
    with _lock:
        if _loaded_at is None:
            return None
    if not _display_enabled():
        return None
    with _lock:
        age = monotonic() - _loaded_at if _loaded_at is not None else None
        return dict(_snapshot) if age is not None and 0 <= age <= SNAPSHOT_TTL_SECONDS else None


def _find(snapshot, record, regional):
    if snapshot is None:
        return None
    code = record.get('regional') if regional is None else regional
    if (not isinstance(code, str) or not code.strip() or code != code.strip()
            or (regional is not None and record.get('regional') not in (None, code))):
        return None
    try:
        return snapshot.get((code, _identifier(record.get('id'))))
    except (ValueError, TypeError):
        return None


def lookup(record, *, regional=None):
    observation = _find(_batch_snapshot(), record, regional)
    return dict(observation) if observation is not None else None


def _project_observation(record, observation):
    return _project_with_source(record, observation)[0]


def _project_with_source(record, observation):
    original = dict(record)
    if (observation is None or original.get('coleta_status_confirmada') is not True
            or original.get('coleta_status_origem') not in BASES
            or original.get('status') not in {'online', 'offline', 'warning'}
            or observation['status'] not in {'online', 'offline', 'warning'}
            or original.get('ativo') is False or original.get('em_manutencao') is True
            or any(original.get(key) is not None and type(original[key]) is not bool
                   for key in ('ativo', 'em_manutencao'))):
        return original, 'cache_local'
    try:
        if (_endpoint(original.get('fortigate_host')) != observation['fortigate_host']
                or _integer(original.get('fortigate_porta'), 1, 65535) != observation['fortigate_porta']
                or _text(original.get('interface_monitorada'), required=True) != observation['interface_monitorada']
                or _ip(_text(original.get('ip'), 80)) != observation['ip']
                or (_identifier(original['sdwan_member_id']) if original.get('sdwan_member_id') not in (None, '') else None)
                != observation['sdwan_member_id']
                or _integer(original.get('priority')) != observation['prioridade']
                or any(_text(original.get(field), 120) != observation[field]
                       for field in ('firewall_serial', 'vdom', 'origem_sync'))
                or original.get('ativo') != observation['ativo']):
            return original, 'cache_local'
        previous = _aware_time(original.get('coletado_em'))
        observed = observation['coletado_em']
        if observed < previous or observed > _now():
            return original, 'cache_local'
        values = {field: observation[field] for field in OBSERVATION_FIELDS}
        if observed == previous:
            matches = all(original.get(field) == value for field, value in values.items())
            return original, 'postgresql' if matches else 'cache_local'
        # Never attribute raw diagnostics/SLA evidence from an older attempt to a SQL observation.
        if any(original.get(field) for field in ('sla_data', 'status_reason', 'status_details', 'warning_resumo', 'erro')):
            return original, 'cache_local'
        collected = datetime.fromisoformat(original['coletado_em'].replace('Z', '+00:00'))
        verified = datetime.fromisoformat(original['ultima_verificacao'].replace('Z', '+00:00'))
        verified_moment = verified.replace(tzinfo=ZoneInfo(SOURCE_TIMEZONE)) if verified.tzinfo is None else verified
        if verified_moment > observed:
            return original, 'cache_local'
        values['coletado_em'] = observed.astimezone(collected.tzinfo).isoformat()
        values['ultima_verificacao'] = (
            observed.astimezone(ZoneInfo(SOURCE_TIMEZONE)).replace(tzinfo=None).isoformat()
            if verified.tzinfo is None else observed.astimezone(verified.tzinfo).isoformat())
        original.update(values)
        return original, 'postgresql'
    except (ValueError, TypeError, KeyError, AttributeError):
        return original, 'cache_local'


def project_records(records, *, regional=None, audit_surface='links'):
    global _last_projection
    if audit_surface not in READ_SURFACES:
        raise ValueError('Superficie de leitura desconhecida.')
    records = list(records)
    if not records:
        return []
    snapshot = _batch_snapshot()
    result = []
    counts = {'postgresql': 0, 'cache_local': 0}
    for record in records:
        projected, source = _project_with_source(record, _find(snapshot, record, regional))
        result.append(projected)
        counts[source] += 1
    with _lock:
        stamp = _now().isoformat()
        if audit_surface == 'links':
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
    return result


def project(record, *, regional=None):
    return project_records([record], regional=regional)[0]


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

        _worker = threading.Thread(target=run, name='link-sql-reader', daemon=True)
        _worker.start()
        return _worker
