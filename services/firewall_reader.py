"""Opt-in firewall/license memory reader; requests never open SQL or run collectors."""

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
import tempfile
from pathlib import Path
import threading
from time import monotonic

from scripts.database.audit_firewall_postgres import (
    CACHE_PATH, FIREWALL_FIELDS, LICENSE_FIELDS, _present, compare_rows,
)
from services.operational_postgres import prepare_snapshot as prepare_cache_snapshot


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-firewalls-read.json'
STATUS_PATH = ROOT / 'output/firewalls_postgres_read_status.json'
REFRESH_SECONDS = 5
SNAPSHOT_TTL_SECONDS = 10
READ_SURFACES = ('firewalls', 'detalhe_regional', 'regionais', 'notificacoes',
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
    'marcador_divergente', 'conteudo_divergente', 'observacao_futura', 'falha_na_leitura',
})


class FirewallReadError(ValueError):
    def __init__(self, code):
        self.code = code if code in FAILURE_CODES else 'falha_na_leitura'
        super().__init__('Leitura SQL de firewalls nao confirmada; fallback local preservado.')


def _now():
    return datetime.now(timezone.utc)


def allowed_runtime():
    return (os.environ.get('COMPUTERNAME', '').upper() == 'RIGEL'
            and os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() == 'production')


def enabled():
    if not allowed_runtime():
        return False
    from services import firewall_observation_storage
    if firewall_observation_storage.enabled():
        return False
    try:
        value = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'))
        return isinstance(value, dict) and value.get('enabled') is True
    except (OSError, ValueError):
        return False


def prepare_snapshot(publication, firewall_rows, license_rows, marker, now):
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise FirewallReadError('data_invalida')
    if publication.published_at > now:
        raise FirewallReadError('publicacao_futura')
    try:
        report = compare_rows(publication, firewall_rows, license_rows, marker)
        firewalls, _ = _present(firewall_rows)
        licenses, _ = _present(license_rows, licenses=True)
    except Exception:
        raise FirewallReadError('estrutura_invalida') from None
    if not report['marcador_confere_com_cache']:
        raise FirewallReadError('marcador_divergente')
    if (not report['conteudo_integral_confere']
            or report['licencas_presentes_sem_firewall_presente']
            or report['indicador_licencas_informadas_divergente_no_banco']):
        raise FirewallReadError('conteudo_divergente')
    by_serial = {}
    for row in licenses.values():
        # Expiry may be in the future; evidence timestamps may not exceed this publication.
        if any(row[index] is not None and row[index] > publication.published_at for index in (8, 13)):
            raise FirewallReadError('observacao_futura')
        by_serial.setdefault(row[0], []).append(dict(zip(LICENSE_FIELDS[1:], row[1:])))
    result = {}
    for row in firewalls.values():
        if row[7] is not None and row[7] > publication.published_at:
            raise FirewallReadError('observacao_futura')
        item = dict(zip(FIREWALL_FIELDS, row))
        item['licencas'] = tuple(sorted(by_serial.get(row[1], []), key=lambda license: (license['nome'], license['tipo'] or '')))
        result[(row[0], row[1])] = item
    return result


def fetch_snapshot():
    if not allowed_runtime():
        raise FirewallReadError('contexto_nao_autorizado')
    try:
        from services import firewall_observation_storage
        if firewall_observation_storage.enabled():
            raise FirewallReadError('contexto_nao_autorizado')
        publication = prepare_cache_snapshot(json.loads(CACHE_PATH.read_text(encoding='utf-8-sig')))
        from services.operational_postgres import connect_collector, _identity

        with connect_collector(read_only=True) as connection:
            with connection.cursor() as cursor:
                cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                cursor.execute("SET LOCAL statement_timeout='3s'")
                _identity(cursor)
                cursor.execute("SELECT coleta_publicada_em,conteudo_sha256 FROM operacional.sincronizacoes WHERE fonte='firewalls'")
                marker = cursor.fetchone()
                fields = ','.join('host(ip)' if field == 'ip' else field for field in FIREWALL_FIELDS)
                cursor.execute(f'SELECT {fields},presente_no_snapshot FROM operacional.firewalls')
                firewalls = cursor.fetchall()
                fields = ','.join('f.serial' if field == 'serial' else f'l.{field}' for field in LICENSE_FIELDS)
                cursor.execute(f'''SELECT {fields},l.presente_no_snapshot FROM operacional.licencas_firewall l
                    JOIN operacional.firewalls f ON f.id=l.firewall_id''')
                licenses = cursor.fetchall()
        return prepare_snapshot(publication, firewalls, licenses, marker, _now())
    except FirewallReadError:
        raise
    except Exception:
        raise FirewallReadError('falha_na_leitura') from None


def _clear():
    global _snapshot, _loaded_at
    with _lock:
        _snapshot, _loaded_at = {}, None


def read_audit_snapshot():
    with _lock:
        return {
            'superficie': 'firewalls', 'fontes': dict(_read_counts),
            'desde_inicio_processo_em_utc': _started_at,
            'ultima_projecao_em_utc': _last_projection,
            'contagens_sao_projecoes_nao_firewalls_unicos': True,
            'por_superficie': {
                'firewalls': {'fontes': dict(_read_counts), 'ultima_projecao_em_utc': _last_projection},
                **{name: {'fontes': dict(item['fontes']),
                          'ultima_projecao_em_utc': item['ultima_projecao_em_utc']}
                   for name, item in _surface_reads.items()},
            },
        }


def _publish_status(mode, count, diagnostic=None, *, primary=None):
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=STATUS_PATH.parent, prefix='.firewall-read-', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump({
                'modo': mode, 'firewalls': count, 'consultado_em_utc': _now().isoformat(),
                'leitura_postgresql_habilitada': True if primary is not None else enabled(),
                'leituras_observadas': read_audit_snapshot() if primary is None else {
                    'desde_inicio_processo_em_utc': _started_at, 'por_superficie': {}},
                'diagnostico': diagnostic if diagnostic in FAILURE_CODES else None,
                **(primary or {}),
            }, stream, ensure_ascii=True, allow_nan=False)
        os.replace(temporary, STATUS_PATH)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def refresh(logger=None):
    global _snapshot, _loaded_at
    from services import firewall_observation_storage as storage
    from services.firewall_observation_repository import FirewallObservationError
    try:
        if storage.enabled():
            return _refresh_primary(logger)
    except FirewallObservationError:
        return _refresh_primary(logger, invalid_config=True) if allowed_runtime() else False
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
        code = exc.code if isinstance(exc, FirewallReadError) else 'falha_na_leitura'
        if logger is not None:
            logger.warning('Leitura SQL de firewalls indisponivel; fallback local preservado. codigo=%s', code)
        try:
            _publish_status('indisponivel_fallback_local', 0, code)
        except Exception:
            pass
        return False


def _refresh_primary(logger=None, *, invalid_config=False):
    from services import firewall_observation_storage as storage
    _clear()
    data = {'backend': 'postgresql_exclusivo', 'fallback_local_permitido': False,
            'registros_confirmados': None, 'licencas_confirmadas': None,
            'revisao': None, 'relatorio_persistido_em': None}
    diagnostic = None
    try:
        if invalid_config or not allowed_runtime():
            raise ValueError()
        snapshot = storage.read(storage.SOURCE_PATH)
        counts = storage.primary_counts(snapshot.payload)
        data.update(registros_confirmados=counts['firewalls'], licencas_confirmadas=counts['licencas'],
                    revisao=snapshot.revision, relatorio_persistido_em=snapshot.stored_at.isoformat())
    except Exception:
        diagnostic = 'falha_na_leitura'
    if allowed_runtime():
        try:
            _publish_status('persistencia_sql_preparada' if diagnostic is None else 'indisponivel',
                            data['registros_confirmados'], diagnostic, primary=data)
        except Exception:
            if logger:
                logger.warning('Telemetria primaria de firewalls indisponivel.')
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


def _find(snapshot, record, regional):
    if snapshot is None:
        return None
    code = record.get('regional') if regional is None else regional
    serial = record.get('serial')
    if (not isinstance(code, str) or not code.strip() or code != code.strip()
            or not isinstance(serial, str) or not serial.strip()
            or (regional is not None and record.get('regional') not in (None, code))
            or record.get('codigo_regional', code) != code):
        return None
    return snapshot.get((code, serial.strip().upper()))


def lookup(record, *, regional=None):
    return deepcopy(_find(_batch_snapshot(), record, regional))


def _operational_status(item):
    availability = item['status_disponibilidade']
    if availability in {'offline', 'inativo', 'unknown', 'maintenance'}:
        return availability
    warning = any((license['notificacao_critica'] or license['notificacao_expirada'])
                  and str(license['status'] or '').lower() != 'offline' for license in item['licencas'])
    return 'warning' if warning else 'online'


def _project_observation(record, observation, operational):
    original = deepcopy(record)
    if (observation is None or original.get('ativo') is False or original.get('em_manutencao') is True
            or any(original.get(key) is not None and type(original[key]) is not bool
                   for key in ('ativo', 'em_manutencao'))
            or original.get('status') in {'maintenance', 'inativo', 'inactive', 'disabled'}
            or original.get('status_disponibilidade') in {'maintenance', 'inativo', 'unknown'}):
        return original, 'cache_local'
    try:
        code = observation['codigo_regional']
        local = prepare_cache_snapshot({
            'success': True, 'atualizado_em': _now().isoformat(),
            'firewalls_por_regional': {code: [original]},
        }).firewalls[0]
        fields = dict(zip(FIREWALL_FIELDS, local[:11]))
        observed = fields['ultima_verificacao']
        # This pilot adopts concordant observations only, never relabeling different attempts.
        if observed is None or observed > _now():
            return original, 'cache_local'
        if operational and original.get('status') == _operational_status(observation):
            fields['status'] = observation['status']
        licenses = tuple(dict(zip(LICENSE_FIELDS[1:], row)) for row in local[11])
        if (any(fields[key] != observation[key] for key in FIREWALL_FIELDS)
                or licenses != observation['licencas']):
            return original, 'cache_local'
        return original, 'postgresql'
    except (ValueError, TypeError, KeyError, AttributeError):
        return original, 'cache_local'


def project_records(records, *, regional=None, operational=False, audit_surface='firewalls'):
    global _last_projection
    if audit_surface not in READ_SURFACES:
        raise ValueError('Superficie de leitura desconhecida.')
    if type(operational) is not bool:
        raise ValueError('Origem de exibicao invalida.')
    from services import firewall_observation_storage
    if firewall_observation_storage.enabled():
        return _project_primary_records(records, regional=regional, operational=operational)
    records = list(records)
    if not records:
        return []
    snapshot = _batch_snapshot()
    result, counts = [], {'postgresql': 0, 'cache_local': 0}
    for record in records:
        projected, source = _project_observation(record, _find(snapshot, record, regional), operational)
        result.append(projected)
        counts[source] += 1
    with _lock:
        stamp = _now().isoformat()
        if audit_surface == 'firewalls':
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


def _project_primary_records(records, *, regional, operational, source=None):
    from services import firewall_observation_storage as storage
    if source is None:
        source = storage.read(storage.SOURCE_PATH).payload['firewalls_por_regional']
    result = []
    for record in records:
        code = regional or record.get('regional') or record.get('codigo_regional')
        serial = record.get('serial')
        match = next((item for item in source.get(code, [])
                      if isinstance(serial, str) and item['serial'].casefold() == serial.casefold()), None)
        # A scoped record may have disappeared or moved. Never infer a new binding.
        if match is None:
            continue
        projected = deepcopy(record)
        projected.update(deepcopy(match))
        projected['regional'] = code
        if operational:
            observation = dict(match)
            observation['status_disponibilidade'] = match.get('status_disponibilidade', 'unknown')
            observation['licencas'] = [dict(item,
                notificacao_critica=item.get('notificacao_critica', False),
                notificacao_expirada=item.get('notificacao_expirada', False),
                status=item.get('status')) for item in match.get('licencas') or []]
            projected['status'] = _operational_status(observation)
        # Current display maintenance/inactivity remains an independent overlay.
        if (record.get('em_manutencao') is True or record.get('ativo') is False
                or record.get('status') in {'maintenance', 'inativo', 'inactive', 'disabled'}):
            for key in ('em_manutencao', 'ativo', 'status', 'status_disponibilidade',
                        'maintenance_source', 'maintenance_scope'):
                if key in record:
                    projected[key] = deepcopy(record[key])
        result.append(projected)
    return result


def project_primary_groups(grouped, *, operational=False, complete=False):
    from services import firewall_observation_storage as storage
    source = storage.read(storage.SOURCE_PATH).payload['firewalls_por_regional']
    if complete:
        # Group keys have already passed the caller's regional access filter.
        # Membership comes from the primary publication, not the older map cache.
        # Reuse cached presentation overlays only for the same regional and serial.
        current = {}
        for code, records in grouped.items():
            previous = {item['serial'].casefold(): item for item in records
                        if isinstance(item.get('serial'), str)}
            current[code] = [previous.get(item['serial'].casefold(), item)
                             for item in source.get(code, [])]
        grouped = current
    return {code: _project_primary_records(records, regional=code, operational=operational, source=source)
            for code, records in grouped.items()}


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

        _worker = threading.Thread(target=run, name='firewall-sql-reader', daemon=True)
        _worker.start()
        return _worker
