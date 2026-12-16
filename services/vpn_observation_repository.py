"""Inactive SQL authority for the full VPN group, without other operational groups."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os

from scripts.database.audit_vpn_observation_source import simulate

MAX_REVISION = 2**63 - 1
READ_SQL = 'SELECT version,revisao,grupo FROM operacional.vpn_observation_runtime WHERE id=1'
PUBLISHED_SQL = 'SELECT version,revisao,grupo,atualizado_em FROM operacional.vpn_observation_runtime WHERE id=1'


class VPNObservationError(RuntimeError):
    def __init__(self, code='indisponivel'):
        self.code = code if code in {'dados_invalidos', 'conflito', 'nao_inicializado'} else 'indisponivel'
        super().__init__('Observacao SQL de VPNs nao confirmada (' + self.code + ').')


@dataclass(frozen=True, repr=False)
class ObservationSnapshot:
    revision: int
    payload: dict
    stored_at: object = None


def validate_group(payload):
    try:
        simulate(payload, now=datetime.now(timezone.utc), allow_empty=True)
    except (ValueError, TypeError, OverflowError, RecursionError, UnicodeError):
        raise VPNObservationError('dados_invalidos') from None
    return deepcopy(payload)


def _revision(value):
    if type(value) is not int or not 1 <= value <= MAX_REVISION:
        raise VPNObservationError('dados_invalidos')


def _decode(row):
    if row is None:
        raise VPNObservationError('nao_inicializado')
    if len(row) != 3 or type(row[0]) is not int or row[0] != 1:
        raise VPNObservationError()
    _revision(row[1])
    return ObservationSnapshot(row[1], validate_group(row[2]))


def _key(row):
    return tuple(row[field] for field in ('device_namespace', 'device', 'vdom', 'tunel'))


def _transition(before, after):
    previous = {_key(row): row for row in before['records']}
    incoming = {_key(row): row for row in after['records']}
    contexts = {key[:3] for key in previous}
    if contexts and contexts != {key[:3] for key in incoming}:
        # An empty group or a different hub has no receipt proving the old scope empty.
        raise VPNObservationError('conflito')
    for key, row in incoming.items():
        old = previous.get(key)
        if old is None:
            continue
        older = datetime.fromisoformat(old['coletado_em'].replace('Z', '+00:00'))
        newer = datetime.fromisoformat(row['coletado_em'].replace('Z', '+00:00'))
        if newer < older or (newer == older and any(row.get(field) != old.get(field) for field in ('status', 'interface'))):
            raise VPNObservationError('conflito')
    # Removing a tunnel requires a newer collection of the same declared context.
    for key in previous.keys() - incoming.keys():
        old_time = datetime.fromisoformat(previous[key]['coletado_em'].replace('Z', '+00:00'))
        times = [datetime.fromisoformat(row['coletado_em'].replace('Z', '+00:00'))
                 for identity, row in incoming.items() if identity[:3] == key[:3]]
        if not times or min(times) <= old_time:
            raise VPNObservationError('conflito')


def _default_connection(*, read_only=False):
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        raise VPNObservationError()
    from services.operational_postgres import connect_collector
    return connect_collector(read_only=read_only)


class VPNObservationRepository:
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
                        from services.vpn_observation_write_guard import lock_vpn_writes
                        lock_vpn_writes(cursor)
                    yield cursor
        except VPNObservationError:
            raise
        except Exception as error:
            raise VPNObservationError('conflito' if getattr(error, 'sqlstate', None) == '23505'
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
                raise VPNObservationError('nao_inicializado')
            if len(row) != 4 or not isinstance(row[3], datetime) or row[3].utcoffset() is None:
                raise VPNObservationError()
            result = _decode(row[:3])
            result = ObservationSnapshot(result.revision, result.payload, row[3])
        return result

    def read_validated(self):
        """Check the primary group and normalized evidence in one read-only snapshot."""
        from services.vpn_observation_projection import prepare_projection
        from scripts.database.sync_fortimanager_vpns import _state, _report, _destination, _marker
        with self._cursor() as cursor:
            cursor.execute(READ_SQL)
            result = _decode(cursor.fetchone())
            catalog = prepare_projection(cursor, result.payload)
            state = _state(cursor)
            report = _report(state, catalog, _destination(cursor, catalog))
            marker = state[1]
            expected = _marker(catalog)
            if (not report['evidencia_atual_confere'] or not report['destino_compativel']
                    or not report['fonte_inicial_compativel'] or marker is None
                    or (marker[1], marker[3], marker[4]) != (expected[1], expected[3], expected[4])
                    or any(row[-2] != marker[0] for row in state[2] if row[-1])):
                raise VPNObservationError('conflito')
        return result

    def initialize(self, payload, *, verify_source):
        payload = validate_group(payload)
        if not callable(verify_source):
            raise VPNObservationError('dados_invalidos')
        with self._cursor(write=True) as cursor:
            cursor.execute('INSERT INTO operacional.vpn_observation_runtime (id,version,grupo) '
                           'VALUES (1,1,%s::jsonb) RETURNING version,revisao,grupo',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False),))
            result = _decode(cursor.fetchone())
            if result.revision != 1 or result.payload != payload:
                raise VPNObservationError('conflito')
            self._projection_writer(cursor, payload, bootstrap=True)
            if verify_source() is not True:
                raise VPNObservationError('conflito')
        return result

    def save(self, payload, *, expected_revision):
        _revision(expected_revision)
        if expected_revision == MAX_REVISION:
            raise VPNObservationError('dados_invalidos')
        payload = validate_group(payload)
        with self._cursor(write=True) as cursor:
            cursor.execute(READ_SQL + ' FOR UPDATE')
            previous = _decode(cursor.fetchone())
            if previous.revision != expected_revision:
                raise VPNObservationError('conflito')
            if previous.payload == payload:
                return previous
            _transition(previous.payload, payload)
            cursor.execute('UPDATE operacional.vpn_observation_runtime '
                           'SET grupo=%s::jsonb,revisao=revisao+1,atualizado_em=CURRENT_TIMESTAMP '
                           'WHERE id=1 AND version=1 AND revisao=%s RETURNING version,revisao,grupo',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False), expected_revision))
            result = _decode(cursor.fetchone())
            if result.revision != expected_revision + 1 or result.payload != payload:
                raise VPNObservationError('conflito')
            self._projection_writer(cursor, payload, bootstrap=False)
        return result


def _project_normalized(cursor, payload, *, bootstrap):
    from services.vpn_observation_projection import prepare_projection
    from scripts.database.sync_fortimanager_vpns import write_catalog_in_transaction
    catalog = prepare_projection(cursor, payload, lock_regional=True)
    result = write_catalog_in_transaction(cursor, catalog, primary_bootstrap=bootstrap)
    if result not in ('sincronizado', 'ja_sincronizado'):
        raise VPNObservationError('conflito')
