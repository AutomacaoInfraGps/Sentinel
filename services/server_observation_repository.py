"""Inactive SQL authority for complete native ICMP observations; no collection."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os

from scripts.database.audit_server_observation_source import simulate
from scripts.database.capture_server_connectivity import _targets

MAX_REVISION = 2**63 - 1
READ_SQL = 'SELECT version,revisao,observacoes FROM operacional.server_observation_runtime WHERE id=1'
CATALOG_SQL = 'SELECT version,revisao,estrutura FROM operacional.estrutura_regional_runtime WHERE id=1'
PRESERVED = ('status', 'tempo_resposta', 'erro', 'ultima_verificacao')


class ServerObservationError(RuntimeError):
    def __init__(self, code='indisponivel'):
        self.code = code if code in {'dados_invalidos', 'conflito', 'nao_inicializado'} else 'indisponivel'
        super().__init__('Observacao SQL de conectividade nao confirmada (' + self.code + ').')


@dataclass(frozen=True, repr=False)
class ObservationSnapshot:
    revision: int
    payload: dict


def _revision(value):
    if type(value) is not int or not 1 <= value <= MAX_REVISION:
        raise ServerObservationError('dados_invalidos')


def _name(address):
    return hashlib.sha256(address.encode('ascii')).hexdigest() + '.json'


def validate_observations(payload):
    try:
        report = simulate(payload, now=datetime.now(timezone.utc), allow_empty=True)
        for observation in payload.values():
            if ((observation.get('status') is None) != (observation.get('ultima_verificacao') is None)
                    or (observation.get('status') is None and observation.get('tempo_resposta') is not None)
                    or (observation['coleta_status_confirmada'] is True and observation.get('erro_coleta_codigo') is not None)):
                raise ValueError()
        if report['arquivos_observacao'] > 10000 or len(json.dumps(payload, ensure_ascii=True).encode()) > 32_000_000:
            raise ValueError()
    except (ValueError, TypeError, OverflowError, RecursionError, UnicodeError):
        raise ServerObservationError('dados_invalidos') from None
    return deepcopy(payload)


def _decode(row):
    if row is None:
        raise ServerObservationError('nao_inicializado')
    if len(row) != 3 or type(row[0]) is not int or row[0] != 1:
        raise ServerObservationError()
    _revision(row[1])
    return ObservationSnapshot(row[1], validate_observations(row[2]))


def _default_connection(*, read_only=False):
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        raise ServerObservationError()
    from services.operational_postgres import connect_collector
    return connect_collector(read_only=read_only)


def _catalog(cursor, revision):
    cursor.execute(CATALOG_SQL)
    row = cursor.fetchone()
    if row is None or len(row) != 3 or type(row[0]) is not int or row[0] != 1 or row[1] != revision:
        raise ServerObservationError('conflito')
    try:
        return _targets(row[2], allow_empty=True)
    except (ValueError, TypeError):
        raise ServerObservationError('conflito') from None


def _check_transition(previous, observation):
    if previous is not None:
        before = datetime.fromisoformat(previous['tentativa_em'])
        after = datetime.fromisoformat(observation['tentativa_em'])
        if after <= before:
            raise ServerObservationError('conflito')
        confirmed = previous.get('ultima_verificacao')
        updated = observation.get('ultima_verificacao')
        if confirmed and (not updated or datetime.fromisoformat(updated) < datetime.fromisoformat(confirmed)):
            raise ServerObservationError('conflito')
        if (confirmed and updated and datetime.fromisoformat(updated) == datetime.fromisoformat(confirmed)
                and any(previous.get(key) != observation.get(key) for key in ('status', 'tempo_resposta', 'erro'))):
            raise ServerObservationError('conflito')
    if observation['coleta_status_confirmada'] is False:
        old = {key: previous[key] for key in PRESERVED if previous is not None and key in previous}
        new = {key: observation[key] for key in PRESERVED if key in observation}
        if old != new:
            raise ServerObservationError('conflito')


class ServerObservationRepository:
    def __init__(self, *, connection_factory=None, identity_validator=None):
        self._connection_factory = connection_factory or _default_connection
        self._identity_validator = identity_validator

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
                        # Serialize against changes to regional/ID/IP before locking observations.
                        from services.server_observation_write_guard import lock_observation_writes
                        lock_observation_writes(cursor)
                    yield cursor
        except ServerObservationError:
            raise
        except Exception as error:
            raise ServerObservationError('conflito' if getattr(error, 'sqlstate', None) == '23505'
                                         else 'indisponivel') from None

    def read(self):
        with self._cursor() as cursor:
            cursor.execute(READ_SQL)
            snapshot = _decode(cursor.fetchone())
        return snapshot

    def read_bound(self, *, verify_projection=False):
        with self._cursor() as cursor:
            cursor.execute(CATALOG_SQL)
            row = cursor.fetchone()
            if row is None or type(row[0]) is not int or row[0] != 1:
                raise ServerObservationError('conflito')
            _revision(row[1])
            targets = _targets(row[2], allow_empty=True)
            cursor.execute(READ_SQL)
            snapshot = _decode(cursor.fetchone())
            if verify_projection:
                from services.server_observation_projection import inspect_projection
                if inspect_projection(cursor, targets, snapshot.payload)[0] is not True:
                    raise ServerObservationError('conflito')
        return snapshot, row[1], targets

    def initialize(self, payload, *, expected_catalog_revision, verify_source):
        _revision(expected_catalog_revision)
        if not callable(verify_source):
            raise ServerObservationError('dados_invalidos')
        payload = validate_observations(payload)
        with self._cursor(write=True) as cursor:
            targets = _catalog(cursor, expected_catalog_revision)
            if set(payload) != {_name(address) for _, _, address in targets}:
                raise ServerObservationError('conflito')
            cursor.execute('INSERT INTO operacional.server_observation_runtime (id,version,observacoes) '
                           'VALUES (1,1,%s::jsonb) RETURNING version,revisao,observacoes',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False),))
            snapshot = _decode(cursor.fetchone())
            if snapshot.revision != 1 or snapshot.payload != payload:
                raise ServerObservationError('conflito')
            from services.server_observation_projection import write_projection
            write_projection(cursor, targets, payload)
            if verify_source() is not True:
                raise ServerObservationError('conflito')
        return snapshot

    def publish(self, target, observation, *, expected_previous, expected_catalog_revision):
        _revision(expected_catalog_revision)
        if (not isinstance(target, tuple) or len(target) != 3
                or not all(isinstance(value, str) and value for value in target)):
            raise ServerObservationError('dados_invalidos')
        try:
            name = _name(target[2])
        except UnicodeError:
            raise ServerObservationError('dados_invalidos') from None
        observation = validate_observations({name: observation})[name]
        if expected_previous is not None:
            expected_previous = validate_observations({name: expected_previous})[name]
        with self._cursor(write=True) as cursor:
            targets = _catalog(cursor, expected_catalog_revision)
            if target not in targets:
                raise ServerObservationError('conflito')
            cursor.execute(READ_SQL + ' FOR UPDATE')
            previous = _decode(cursor.fetchone())
            stored = previous.payload.get(name)
            if stored != expected_previous:
                raise ServerObservationError('conflito')
            if observation == stored:
                return previous  # Reusing the same attempt is not a new collection.
            _check_transition(stored, observation)
            if previous.revision == MAX_REVISION:
                raise ServerObservationError('dados_invalidos')
            payload = previous.payload
            payload[name] = observation
            validate_observations(payload)
            cursor.execute('UPDATE operacional.server_observation_runtime '
                           'SET observacoes=%s::jsonb,revisao=revisao+1,atualizado_em=CURRENT_TIMESTAMP '
                           'WHERE id=1 AND version=1 AND revisao=%s '
                           'RETURNING version,revisao,observacoes',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False), previous.revision))
            result = _decode(cursor.fetchone())
            if result.revision != previous.revision + 1 or result.payload != payload:
                raise ServerObservationError('conflito')
            from services.server_observation_projection import write_projection
            write_projection(cursor, targets, payload)
        return result
