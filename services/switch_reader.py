"""Memory-backed switch status reader with optional request-scoped SQL metadata."""

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import os
import tempfile
import threading
from time import monotonic
from zoneinfo import ZoneInfo

from scripts.database.audit_switch_postgres import COLUMNS, compare_rows
from scripts.database.import_firewall_cache import ImportErrorSafe, _observation
from scripts.database.import_switch_catalog import SOURCE, _scalar_text
from services.operational_postgres import SOURCE_TIMEZONE
from services.operational_switch_postgres import load_switch_publication


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-switches-read.json'
STATUS_PATH = ROOT / 'output/switches_postgres_read_status.json'
REFRESH_SECONDS = 5
SNAPSHOT_TTL_SECONDS = 10
READ_SURFACES = ('switches', 'detalhe_regional', 'regionais', 'notificacoes',
                 'mapa', 'fluxo_neural', 'exportacao_fluxo_neural')
_snapshot = {}
_loaded_at = None
_lock = threading.Lock()
_startup_lock = threading.Lock()
_worker = None
_read_counts = {'postgresql': 0, 'cache_local': 0}
_last_projection = None
_protected_count = 0
_surface_reads = {}
_started_at = datetime.now(timezone.utc).isoformat()
MAINTENANCE_FIELDS = {
    'em_manutencao': 'em_manutencao', 'maintenance_status': 'maintenance_status',
    'maintenance_type': 'maintenance_type', 'maintenanceid': 'maintenance_id',
    'maintenance_scope': 'maintenance_scope',
}
FAILURE_CODES = frozenset({
    'contexto_nao_autorizado', 'publicacao_incremental', 'publicacao_vazia',
    'data_validacao_invalida', 'publicacao_futura', 'estrutura_invalida',
    'marcador_divergente', 'conteudo_divergente', 'observacao_futura', 'falha_na_leitura',
})
FAILURE_STAGES = frozenset({
    'leitura_publicacao', 'conexao', 'configuracao_transacao', 'identidade_sql',
    'leitura_marcador', 'leitura_linhas', 'finalizacao_transacao',
    'validacao', 'leitura_snapshot', 'publicacao_status',
})


def _sqlstate(value):
    return value if (isinstance(value, str) and len(value) == 5
                     and value.isascii() and all(character in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'
                                                for character in value)) else None


def sanitize_diagnostic(value):
    if not isinstance(value, dict):
        return None
    code, stage = value.get('codigo'), value.get('etapa')
    return {
        'codigo': code if isinstance(code, str) and code in FAILURE_CODES else 'falha_na_leitura',
        'etapa': stage if isinstance(stage, str) and stage in FAILURE_STAGES else 'leitura_snapshot',
        'sqlstate': _sqlstate(value.get('sqlstate')),
    }


class SwitchReadError(ValueError):
    def __init__(self, code, stage='validacao', sqlstate=None):
        self.diagnostic = sanitize_diagnostic({'codigo': code, 'etapa': stage, 'sqlstate': sqlstate})
        super().__init__('Leitura SQL de switches nao confirmada.')


def failure_summary(exc, stage='leitura_snapshot'):
    if isinstance(exc, SwitchReadError):
        return sanitize_diagnostic(exc.diagnostic)
    return sanitize_diagnostic({'codigo': 'falha_na_leitura', 'etapa': stage,
                                'sqlstate': getattr(exc, 'sqlstate', None)})


def _now():
    return datetime.now(timezone.utc)


def allowed_runtime():
    return (os.environ.get('COMPUTERNAME', '').upper() == 'RIGEL'
            and os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() == 'production')


def enabled():
    if not allowed_runtime():
        return False
    from services import switch_observation_storage
    if switch_observation_storage.enabled():
        return False
    try:
        value = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'))
        return isinstance(value, dict) and value.get('enabled') is True
    except (OSError, ValueError):
        return False


def prepare_snapshot(publication, rows, marker, now):
    """Expose only exactly reconciled published identities, including partial batches."""
    if not publication.rows:
        raise SwitchReadError('publicacao_vazia')
    if now.utcoffset() is None:
        raise SwitchReadError('data_validacao_invalida')
    if publication.published_at > now:
        raise SwitchReadError('publicacao_futura')
    try:
        report = compare_rows(publication, rows, marker)
    except Exception:
        raise SwitchReadError('estrutura_invalida') from None
    if not report['marcador_confere_com_publicacao']:
        raise SwitchReadError('marcador_divergente')
    if (report['ausentes_no_banco']
            or report['comparacao']['linhas_integralmente_iguais'] != len(publication.rows)
            or (publication.full_inventory and report['presentes_fora_da_publicacao'])):
        raise SwitchReadError('conteudo_divergente')
    published_keys = {row[:2] for row in publication.rows}
    result = {}
    for row in rows:
        # Unpublished SQL rows are not evidence for this batch; requests keep their local data.
        if not row[-1] or row[:2] not in published_keys:
            continue
        item = dict(zip(COLUMNS, row[:-1]))
        if item['ultima_verificacao'] is not None and item['ultima_verificacao'] > now:
            raise SwitchReadError('observacao_futura')
        result[(item['tipo_origem'], item['id_origem'])] = item
    return result


def fetch_snapshot():
    if not allowed_runtime():
        raise SwitchReadError('contexto_nao_autorizado')
    from services import switch_observation_storage
    if switch_observation_storage.enabled():
        raise SwitchReadError('falha_na_leitura')
    stage = 'leitura_publicacao'
    try:
        publication = load_switch_publication()
        from services.operational_postgres import connect_collector, _identity

        stage = 'conexao'
        with connect_collector(read_only=True) as connection:
            with connection.cursor() as cursor:
                stage = 'configuracao_transacao'
                cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                cursor.execute("SET LOCAL statement_timeout='3s'")
                stage = 'identidade_sql'
                _identity(cursor)
                stage = 'leitura_marcador'
                cursor.execute('''SELECT publicado_em,conteudo_sha256
                    FROM operacional.sincronizacoes_switches WHERE fonte=%s''', (SOURCE,))
                marker = cursor.fetchone()
                stage = 'leitura_linhas'
                fields = ','.join('host(ip)' if name == 'ip' else name for name in COLUMNS)
                cursor.execute(f'SELECT {fields},presente_no_snapshot FROM operacional.switches WHERE fonte=%s', (SOURCE,))
                rows = cursor.fetchall()
                stage = 'finalizacao_transacao'
        stage = 'validacao'
        return prepare_snapshot(publication, rows, marker, _now())
    except SwitchReadError:
        raise
    except Exception as exc:
        safe = failure_summary(exc, stage)
        raise SwitchReadError(safe['codigo'], safe['etapa'], safe['sqlstate']) from None


def _clear():
    global _snapshot, _loaded_at
    with _lock:
        _snapshot, _loaded_at = {}, None


def read_audit_snapshot():
    with _lock:
        return {
            'superficie': 'switches', 'fontes': dict(_read_counts),
            'status_protegido_preservado': _protected_count,
            'desde_inicio_processo_em_utc': _started_at,
            'ultima_projecao_em_utc': _last_projection,
            'contagens_sao_projecoes_nao_switches_unicos': True,
            'por_superficie': {
                'switches': {
                    'fontes': dict(_read_counts),
                    'status_protegido_preservado': _protected_count,
                    'ultima_projecao_em_utc': _last_projection,
                },
                **{name: {
                    'fontes': dict(item['fontes']),
                    'status_protegido_preservado': item['status_protegido_preservado'],
                    'ultima_projecao_em_utc': item['ultima_projecao_em_utc'],
                } for name, item in _surface_reads.items()},
            },
        }


def _publish_status(mode, count, *, diagnostic=None, primary=None):
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=STATUS_PATH.parent, prefix='.switch-read-', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump({
                'modo': mode, 'switches': count, 'consultado_em_utc': _now().isoformat(),
                'leitura_postgresql_habilitada': True if primary is not None else enabled(),
                'fallback_local_preservado': primary is None,
                'superficies_preparadas': list(READ_SURFACES),
                'leituras_observadas': read_audit_snapshot() if primary is None else {
                    'desde_inicio_processo_em_utc': _started_at, 'por_superficie': {}},
                'diagnostico': sanitize_diagnostic(diagnostic),
                **(primary or {}),
            }, stream, ensure_ascii=True, allow_nan=False)
        os.replace(temporary, STATUS_PATH)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def refresh(logger=None):
    global _snapshot, _loaded_at
    from services import switch_observation_storage as storage
    from services.switch_observation_repository import SwitchObservationError
    try:
        if storage.enabled():
            return _refresh_primary(logger)
    except SwitchObservationError:
        return _refresh_primary(logger, invalid_config=True) if allowed_runtime() else False
    if not enabled():
        _clear()
        if STATUS_PATH.exists():
            try:
                _publish_status('desabilitado', 0)
            except Exception:
                pass
        return False
    stage = 'leitura_snapshot'
    try:
        snapshot = fetch_snapshot()
        if not enabled():
            _clear()
            return False
        with _lock:
            _snapshot, _loaded_at = snapshot, monotonic()
        stage = 'publicacao_status'
        _publish_status('leitura_preparada', len(snapshot))
        return True
    except Exception as exc:
        _clear()
        diagnostic = failure_summary(exc, stage)
        (logger or logging.getLogger(__name__)).warning(
            'Leitura SQL de switches indisponivel; fallback local preservado. codigo=%s etapa=%s SQLSTATE=%s',
            diagnostic['codigo'], diagnostic['etapa'], diagnostic['sqlstate'] or 'indisponivel')
        try:
            _publish_status('indisponivel_fallback_local', 0, diagnostic=diagnostic)
        except Exception:
            pass
        return False


def _refresh_primary(logger=None, *, invalid_config=False):
    from services import switch_observation_storage as storage
    _clear()
    data = {'backend': 'postgresql_exclusivo', 'fallback_local_permitido': False,
            'registros_confirmados': None, 'revisao': None, 'relatorio_persistido_em': None}
    diagnostic = None
    try:
        if invalid_config or not allowed_runtime():
            raise ValueError()
        snapshot = storage.read(storage.SOURCE_PATH)
        data.update(registros_confirmados=len(snapshot.payload), revisao=snapshot.revision,
                    relatorio_persistido_em=snapshot.stored_at.isoformat())
    except Exception as exc:
        diagnostic = failure_summary(exc)
    if allowed_runtime():
        try:
            _publish_status('persistencia_sql_preparada' if diagnostic is None else 'indisponivel',
                            data['registros_confirmados'], diagnostic=diagnostic, primary=data)
        except Exception:
            if logger:
                logger.warning('Telemetria primaria de switches indisponivel.')
    return diagnostic is None


def _batch_snapshot():
    with _lock:
        if _loaded_at is None:
            return None
    if not enabled():
        return None
    with _lock:
        age = monotonic() - _loaded_at if _loaded_at is not None else None
        return dict(_snapshot) if age is not None and 0 <= age <= SNAPSHOT_TTL_SECONDS else None


def _find(snapshot, record, cache_key=None):
    if snapshot is None:
        return None
    if record.get('local_only') is not None and type(record['local_only']) is not bool:
        return None
    if record.get('local_only') is True:
        if not isinstance(cache_key, str) or not cache_key.strip():
            return None
        identity = ('local', cache_key.strip().casefold())
    else:
        identifier = record.get('hostid')
        identifier = str(identifier) if type(identifier) is int else identifier
        if not isinstance(identifier, str) or not identifier.isascii() or not identifier.isdigit() or identifier.startswith('0'):
            return None
        identity = ('zabbix', identifier)
    return snapshot.get(identity)


def lookup(record, *, cache_key=None):
    item = _find(_batch_snapshot(), record, cache_key)
    return dict(item) if item is not None else None


def _project_observation(record, observation, *, regional_scope=None):
    original = dict(record)
    if any(original.get(key) is not None and type(original[key]) is not bool
           for key in ('ativo', 'em_manutencao')):
        return original, 'cache_local'
    binding_matches = observation is not None and original.get('regional') == observation['regional_origem']
    if observation is not None and regional_scope is not None:
        # Operational state uses the canonical code; SQL retains both the code and raw origin.
        binding_matches = (
            observation['codigo_regional'] == regional_scope
            and original.get('regional') in {regional_scope, observation['regional_origem']}
            and (original.get('regional_zabbix') in (None, '')
                 or original['regional_zabbix'] == observation['regional_origem'])
        )
    if (observation is None or original.get('ativo') is False
            or original.get('em_manutencao') is True
            or original.get('status') not in {'online', 'offline', 'warning'}
            or observation['status'] not in {'online', 'offline', 'warning', 'maintenance', 'inativo'}
            or not binding_matches
            or original.get('ip') not in {observation['endereco'], observation['ip']}):
        return original, 'cache_local'
    try:
        zone = ZoneInfo(SOURCE_TIMEZONE)
        previous = _observation(original.get('ultima_verificacao'), zone)
        observed = observation['ultima_verificacao']
        if previous is None or observed is None or observed < previous or observed > _now():
            return original, 'cache_local'
        warnings = original.get('warning_problemas')
        if warnings is not None and not isinstance(warnings, list):
            return original, 'cache_local'
        if (len(warnings) if warnings is not None else None) != observation['alertas_ativos']:
            return original, 'cache_local'
        values = {'status': observation['status']}
        for local, sql in MAINTENANCE_FIELDS.items():
            value = original.get(local)
            if local not in {'em_manutencao', 'maintenance_scope'}:
                value = _scalar_text(value, 120)
            if observed == previous and value != observation[sql]:
                return original, 'cache_local'
            if observation[sql] != value:
                values[local] = observation[sql]
        if observed == previous:
            return original, 'postgresql' if original.get('status') == observation['status'] else 'cache_local'
        if warnings or any(original.get(key) for key in ('status_reason', 'status_details', 'warning_resumo')):
            return original, 'cache_local'
        stamp = datetime.fromisoformat(original['ultima_verificacao'].strip().replace('Z', '+00:00'))
        values['ultima_verificacao'] = (
            observed.astimezone(zone).replace(tzinfo=None).isoformat() if stamp.tzinfo is None
            else observed.astimezone(stamp.tzinfo).isoformat())
        original.update(values)
        return original, 'postgresql'
    except (ValueError, TypeError, KeyError, ImportErrorSafe):
        return original, 'cache_local'


def project_records(records, *, cache_keys=None, audit_surface='switches', regional_scope=None):
    global _last_projection, _protected_count
    if audit_surface not in READ_SURFACES:
        raise ValueError('Superficie de leitura desconhecida.')
    if regional_scope is not None and (
            audit_surface == 'switches'
            or not isinstance(regional_scope, str)
            or not regional_scope.strip() or regional_scope != regional_scope.strip()):
        raise ValueError('Escopo regional de leitura invalido.')
    records = list(records)
    keys = list(cache_keys) if cache_keys is not None else [None] * len(records)
    if len(keys) != len(records):
        raise ValueError('Quantidade de chaves de switches divergente.')
    from services import switch_observation_storage
    if switch_observation_storage.enabled():
        return _project_primary(records, keys, regional_scope=regional_scope)
    if not records:
        return []
    snapshot = _batch_snapshot()
    result = []
    counts = {'postgresql': 0, 'cache_local': 0}
    protected = 0
    for item, key in zip(records, keys):
        projected, source = _project_observation(item, _find(snapshot, item, key), regional_scope=regional_scope)
        result.append(projected)
        counts[source] += 1
        protected += (source == 'cache_local' and (
            item.get('em_manutencao') is True or item.get('ativo') is False
            or item.get('status') not in {'online', 'offline', 'warning'}))
    from services.switch_metadata_storage import project as project_metadata
    result = project_metadata(result)
    with _lock:
        stamp = _now().isoformat()
        if audit_surface == 'switches':
            for source, count in counts.items():
                _read_counts[source] += count
            _protected_count += protected
            _last_projection = stamp
        else:
            surface = _surface_reads.setdefault(audit_surface, {
                'fontes': {'postgresql': 0, 'cache_local': 0},
                'status_protegido_preservado': 0, 'ultima_projecao_em_utc': None,
            })
            for source, count in counts.items():
                surface['fontes'][source] += count
            surface['status_protegido_preservado'] += protected
            surface['ultima_projecao_em_utc'] = stamp
    return result


def project(record, *, cache_key=None):
    return project_records([record], cache_keys=[cache_key])[0]


def _project_primary(records, keys, *, regional_scope):
    from copy import deepcopy
    from services import switch_observation_storage as storage
    from services.switch_observation_repository import SwitchObservationError, source_identity
    from services.switch_metadata_storage import project as metadata
    snapshot, bindings = storage.read_projection()
    index = {source_identity(name, item): item for name, item in snapshot.payload.items()}
    result = []
    for original, cache_key in zip(records, keys):
        name = cache_key or original.get('host') or original.get('nome')
        try:
            identity = source_identity(name, original)
        except (ValueError, AttributeError):
            raise SwitchObservationError('conflito') from None
        item = index.get(identity)
        if item is None:
            raise SwitchObservationError('conflito')
        binding_matches = (bindings.get(identity) == regional_scope if regional_scope is not None else
                           original.get('regional') in {item.get('regional'), bindings.get(identity)})
        if not binding_matches:
            raise SwitchObservationError('conflito')
        projected = deepcopy(original)
        projected.update(deepcopy(item))
        if regional_scope is not None:
            projected['regional'] = original.get('regional', regional_scope)
        if original.get('em_manutencao') is True or original.get('ativo') is False:
            for field in ('status', 'ativo', *MAINTENANCE_FIELDS):
                if field in original:
                    projected[field] = deepcopy(original[field])
        result.append(projected)
    return metadata(result)


def primary_regional_groups(codes):
    """Build regional inventory from one authoritative snapshot and its SQL bindings."""
    from copy import deepcopy
    from services import switch_observation_storage as storage
    from services.switch_observation_repository import source_identity
    snapshot, bindings = storage.read_projection()
    groups = {code: [] for code in codes}
    for name, item in snapshot.payload.items():
        code = bindings[source_identity(name, item)]
        if code not in groups:
            continue
        record = deepcopy(item)
        record['host'] = name
        record['regional'] = code
        groups[code].append(record)
    return groups


def start_reader(logger=None):
    global _worker
    if not allowed_runtime():
        return None
    with _startup_lock:
        if _worker is not None and _worker.is_alive():
            return _worker

        def run():
            while True:
                refresh(logger or logging.getLogger(__name__))
                threading.Event().wait(REFRESH_SECONDS)

        _worker = threading.Thread(target=run, name='switch-sql-reader', daemon=True)
        _worker.start()
        return _worker
