"""Inactive SQL authority for the complete UniFi snapshot; no files, equipment or jobs."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os

from scripts.database.audit_unifi_observation_source import simulate
from scripts.database.capture_ap_radio_catalog import _controller
from scripts.database.audit_ap_sources import _mac

MAX_REVISION = 2**63 - 1
READ_SQL = 'SELECT version,revisao,snapshot FROM operacional.unifi_observation_runtime WHERE id=1'
PUBLISHED_SQL = 'SELECT version,revisao,snapshot,atualizado_em FROM operacional.unifi_observation_runtime WHERE id=1'


class UniFiObservationError(RuntimeError):
    def __init__(self, code='indisponivel'):
        self.code = code if code in {'dados_invalidos', 'conflito', 'nao_inicializado'} else 'indisponivel'
        super().__init__('Snapshot SQL UniFi nao confirmado (' + self.code + ').')


@dataclass(frozen=True, repr=False)
class ObservationSnapshot:
    revision: int
    payload: dict
    stored_at: object = None


def validate_snapshot(payload):
    try:
        simulate(payload, now=datetime.now(timezone.utc), allow_empty=True)
    except (ValueError, TypeError, OverflowError, RecursionError, UnicodeError):
        raise UniFiObservationError('dados_invalidos') from None
    return deepcopy(payload)


def _revision(value):
    if type(value) is not int or not 1 <= value <= MAX_REVISION:
        raise UniFiObservationError('dados_invalidos')


def _decode(row):
    if row is None:
        raise UniFiObservationError('nao_inicializado')
    if len(row) != 3 or type(row[0]) is not int or row[0] != 1:
        raise UniFiObservationError()
    _revision(row[1])
    payload = validate_snapshot(row[2])
    _ready(payload)
    return ObservationSnapshot(row[1], payload)


def _stamp(value):
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if result.utcoffset() is None:
            raise ValueError()
        return result
    except (ValueError, AttributeError):
        raise UniFiObservationError('dados_invalidos') from None


def _ready(payload):
    """A publishable inventory needs receipts, beyond the source auditor's structural check."""
    sites = {site['id']: site for site in payload['sites']}
    counts = {key: 0 for key in sites}
    for ap in payload['aps']:
        site_id = ap.get('site_id')
        if (site_id not in sites or ap.get('coleta_status_confirmada') is not True
                or ap.get('radios_nativos') is None):
            raise UniFiObservationError('dados_invalidos')
        _stamp(ap.get('coletado_em'))
        if ap.get('coletado_em') != sites[site_id].get('coletado_em'):
            raise UniFiObservationError('dados_invalidos')
        if ap.get('radios_nativos') is not None and ap['radios_nativos']['recebido_em'] != ap['coletado_em']:
            raise UniFiObservationError('dados_invalidos')
        counts[site_id] += 1
    for key, site in sites.items():
        if (site.get('coleta_aps_confirmada') is not True or site.get('total_aps') != counts[key]
                or site.get('coleta_wlans_confirmada') is not True
                or not isinstance(site.get('wlans_configuradas'), list)
                or not isinstance(site.get('redes_wifi'), list)):
            raise UniFiObservationError('dados_invalidos')
        _stamp(site.get('coletado_em'))
        _stamp(site.get('wlans_coletadas_em'))


def _transition(before, after):
    old_endpoint = _controller({'host': before['controller']['ip'], 'porta': before['controller']['porta']})
    new_endpoint = _controller({'host': after['controller']['ip'], 'porta': after['controller']['porta']})
    if old_endpoint != new_endpoint:
        raise UniFiObservationError('conflito')
    old_sites = {site['id']: site for site in before['sites']}
    new_sites = {site['id']: site for site in after['sites']}
    # The current collector can omit a failed/empty site. There is no receipt
    # authorizing removal of a known site, so reject the whole replacement.
    if not set(old_sites) <= set(new_sites):
        raise UniFiObservationError('conflito')
    for key, old in old_sites.items():
        new = new_sites[key]
        for field, content in (('coletado_em', 'aps'), ('wlans_coletadas_em', 'wlans_configuradas')):
            previous_time, incoming_time = _stamp(old[field]), _stamp(new[field])
            if content == 'aps':
                previous = [ap for ap in before['aps'] if ap['site_id'] == key]
                incoming = [ap for ap in after['aps'] if ap['site_id'] == key]
                # Compare by native identity, not incidental collector ordering.
                previous = sorted(previous, key=lambda ap: _mac(ap['mac']))
                incoming = sorted(incoming, key=lambda ap: _mac(ap['mac']))
            else:
                previous = sorted(old[content], key=lambda row: row['wlan_id'])
                incoming = sorted(new[content], key=lambda row: row['wlan_id'])
            if incoming_time < previous_time or (incoming_time == previous_time and incoming != previous):
                raise UniFiObservationError('conflito')
    previous_aps = {_mac(ap['mac']): ap for ap in before['aps']}
    for ap in after['aps']:
        old = previous_aps.get(_mac(ap['mac']))
        if old is not None:
            old_time, new_time = _stamp(old['coletado_em']), _stamp(ap['coletado_em'])
            if new_time < old_time or (new_time == old_time and ap != old):
                raise UniFiObservationError('conflito')
            for field in ('configuracoes', 'estatisticas'):
                if (old['radios_nativos'][field]['situacao'] == 'presente'
                        and ap['radios_nativos'][field]['situacao'] != 'presente'):
                    raise UniFiObservationError('conflito')


def _default_connection(*, read_only=False):
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        raise UniFiObservationError()
    from services.operational_postgres import connect_collector
    return connect_collector(read_only=read_only)


class UniFiObservationRepository:
    def __init__(self, *, connection_factory=None, identity_validator=None, projection_writer=None):
        self._connection_factory = connection_factory or _default_connection
        self._identity_validator = identity_validator
        self._projection_writer = projection_writer or _project_normalized

    @contextmanager
    def _cursor(self, *, write=False):
        try:
            from services.operational_postgres import _identity
            with self._connection_factory(read_only=not write) as connection:
                with connection.cursor() as cursor:
                    cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED' if write else
                                   'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                    cursor.execute("SET LOCAL lock_timeout='2s'")
                    cursor.execute("SET LOCAL statement_timeout='5s'")
                    (self._identity_validator or _identity)(cursor)
                    if write:
                        from services.unifi_observation_write_guard import lock_unifi_writes
                        lock_unifi_writes(cursor)
                    yield cursor
        except UniFiObservationError:
            raise
        except Exception as error:
            raise UniFiObservationError('conflito' if getattr(error, 'sqlstate', None) == '23505'
                                      else 'indisponivel') from None

    def read(self):
        with self._cursor() as cursor:
            cursor.execute(READ_SQL)
            result = _decode(cursor.fetchone())
        return result

    def read_published(self):
        with self._cursor() as cursor:
            cursor.execute(PUBLISHED_SQL)
            row = cursor.fetchone()
            if row is None:
                raise UniFiObservationError('nao_inicializado')
            if len(row) != 4 or not isinstance(row[3], datetime) or row[3].utcoffset() is None:
                raise UniFiObservationError()
            result = _decode(row[:3])
            result = ObservationSnapshot(result.revision, result.payload, row[3])
        return result

    def read_validated(self):
        from services.unifi_observation_projection import verify
        with self._cursor() as cursor:
            cursor.execute(READ_SQL)
            result = _decode(cursor.fetchone())
            verify(cursor, result.payload)
        return result

    def read_projection(self):
        """Read the primary document and its SQL site bindings in one short snapshot."""
        from scripts.database.import_ap_catalog import CONTROLLER_ID, _text
        with self._cursor() as cursor:
            cursor.execute(PUBLISHED_SQL)
            row = cursor.fetchone()
            if row is None:
                raise UniFiObservationError('nao_inicializado')
            if len(row) != 4 or not isinstance(row[3], datetime) or row[3].utcoffset() is None:
                raise UniFiObservationError()
            result = _decode(row[:3])
            result = ObservationSnapshot(result.revision, result.payload, row[3])
            endpoint = _controller({'host': result.payload['controller']['ip'],
                                    'porta': result.payload['controller']['porta']})
            cursor.execute('SELECT host,porta FROM operacional.controladoras_unifi WHERE id=%s', (CONTROLLER_ID,))
            if cursor.fetchone() != (endpoint['host'], endpoint['porta']):
                raise UniFiObservationError('conflito')
            # Compare the SQL projection using the writer's text rule. The native
            # snapshot keeps its original spelling; site IDs remain the identity.
            expected = {site['id']: _text(site['nome'], required=True) for site in result.payload['sites']}
            cursor.execute('SELECT id_origem,nome,codigo_regional FROM operacional.sites_unifi '
                           'WHERE controladora_id=%s AND id_origem=ANY(%s)', (CONTROLLER_ID, list(expected)))
            bindings = {}
            for identity, name, code in cursor.fetchall():
                if identity in bindings or identity not in expected or expected[identity] != name:
                    raise UniFiObservationError('conflito')
                bindings[identity] = code
            if set(bindings) != set(expected):
                raise UniFiObservationError('conflito')
        return result, bindings

    def initialize(self, payload, *, verify_source):
        payload = validate_snapshot(payload)
        _ready(payload)
        if not callable(verify_source):
            raise UniFiObservationError('dados_invalidos')
        with self._cursor(write=True) as cursor:
            cursor.execute('INSERT INTO operacional.unifi_observation_runtime (id,version,snapshot) '
                           'VALUES (1,1,%s::jsonb) RETURNING version,revisao,snapshot',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False),))
            result = _decode(cursor.fetchone())
            if result.revision != 1 or result.payload != payload:
                raise UniFiObservationError('conflito')
            self._projection_writer(cursor, payload, bootstrap=True)
            if verify_source() is not True:
                raise UniFiObservationError('conflito')
        return result

    def save(self, payload, *, expected_revision):
        _revision(expected_revision)
        if expected_revision == MAX_REVISION:
            raise UniFiObservationError('dados_invalidos')
        payload = validate_snapshot(payload)
        _ready(payload)
        with self._cursor(write=True) as cursor:
            cursor.execute(READ_SQL + ' FOR UPDATE')
            previous = _decode(cursor.fetchone())
            if previous.revision != expected_revision:
                raise UniFiObservationError('conflito')
            if previous.payload == payload:
                return previous
            _transition(previous.payload, payload)
            cursor.execute('UPDATE operacional.unifi_observation_runtime '
                           'SET snapshot=%s::jsonb,revisao=revisao+1,atualizado_em=CURRENT_TIMESTAMP '
                           'WHERE id=1 AND version=1 AND revisao=%s RETURNING version,revisao,snapshot',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False), expected_revision))
            result = _decode(cursor.fetchone())
            if result.revision != expected_revision + 1 or result.payload != payload:
                raise UniFiObservationError('conflito')
            self._projection_writer(cursor, payload, bootstrap=False)
        return result


def _project_normalized(cursor, payload, *, bootstrap):
    from services.unifi_observation_projection import project
    project(cursor, payload, bootstrap=bootstrap)
