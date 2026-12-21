"""Inactive full switch observation authority; no files, equipment or jobs."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import os
import re

from scripts.database.audit_switch_observation_source import simulate, _identity as source_identity

MAX_REVISION = 2**63 - 1
READ_SQL = 'SELECT version,revisao,relatorio FROM operacional.switch_observation_runtime WHERE id=1'
PUBLISHED_SQL = 'SELECT version,revisao,relatorio,atualizado_em FROM operacional.switch_observation_runtime WHERE id=1'
UPDATE_SQL = ('UPDATE operacional.switch_observation_runtime '
              'SET relatorio=%s::jsonb,revisao=revisao+1,atualizado_em=CURRENT_TIMESTAMP '
              'WHERE id=1 AND version=1 AND revisao=%s RETURNING version,revisao,relatorio')


class SwitchObservationError(RuntimeError):
    def __init__(self, code='indisponivel'):
        self.code = code if code in {'dados_invalidos', 'conflito', 'nao_inicializado'} else 'indisponivel'
        super().__init__('Observacao SQL de switches nao confirmada (' + self.code + '). Sem fallback local.')


@dataclass(frozen=True, repr=False)
class ObservationSnapshot:
    revision: int
    payload: dict
    stored_at: object = None


def validate_report(payload):
    try:
        if not isinstance(payload, dict) or any(not isinstance(key, str) for key in payload):
            raise ValueError()
        raw = json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(',', ':')).encode()
        simulate(raw, allow_empty=True)
    except Exception:
        raise SwitchObservationError('dados_invalidos') from None
    return deepcopy(payload)


def _revision(value):
    if type(value) is not int or not 1 <= value <= MAX_REVISION:
        raise SwitchObservationError('dados_invalidos')


def _decode(row):
    if row is None:
        raise SwitchObservationError('nao_inicializado')
    if len(row) != 3 or type(row[0]) is not int or row[0] != 1:
        raise SwitchObservationError()
    _revision(row[1])
    return ObservationSnapshot(row[1], validate_report(row[2]))


def merge_publication(previous, updates, *, full_inventory):
    if type(full_inventory) is not bool:
        raise SwitchObservationError('dados_invalidos')
    previous, updates = validate_report(previous), validate_report(updates)
    if full_inventory:
        result = deepcopy(updates)
        incoming = {source_identity(name, item) for name, item in result.items()}
        for name, item in previous.items():
            if item.get('local_only') is True and source_identity(name, item) not in incoming:
                if name in result:
                    raise SwitchObservationError('conflito')
                result[name] = deepcopy(item)
    else:
        result = deepcopy(previous)
        names = {source_identity(name, item): name for name, item in previous.items()}
        for name, item in updates.items():
            identity = source_identity(name, item)
            if name in result and source_identity(name, result[name]) != identity:
                raise SwitchObservationError('conflito')
            old_name = names.get(identity)
            if old_name is not None:
                del result[old_name]
            result[name] = deepcopy(item)
    return validate_report(result)


def _default_connection(*, read_only=False):
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        raise SwitchObservationError()
    from services.operational_postgres import connect_collector
    return connect_collector(read_only=read_only)


class SwitchObservationRepository:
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
                        from services.switch_observation_write_guard import lock_switch_writes
                        lock_switch_writes(cursor)
                    yield cursor
        except SwitchObservationError:
            raise
        except Exception as error:
            state = getattr(error, 'sqlstate', None)
            safe_state = state if isinstance(state, str) and re.fullmatch('[0-9A-Z]{5}', state) else 'ausente'
            logging.getLogger(__name__).warning(
                'switch_sql_failure write=%s type=%s sqlstate=%s', write, type(error).__name__, safe_state)
            raise SwitchObservationError('conflito' if getattr(error, 'sqlstate', None) == '23505'
                                         else 'indisponivel') from None

    def read(self):
        with self._cursor() as cursor:
            cursor.execute(READ_SQL)
            return _decode(cursor.fetchone())

    def read_published(self):
        with self._cursor() as cursor:
            cursor.execute(PUBLISHED_SQL)
            row = cursor.fetchone()
            if row is None:
                raise SwitchObservationError('nao_inicializado')
            if len(row) != 4 or not isinstance(row[3], datetime) or row[3].utcoffset() is None:
                raise SwitchObservationError()
            snapshot = _decode(row[:3])
            return ObservationSnapshot(snapshot.revision, snapshot.payload, row[3])

    def read_projection(self):
        from scripts.database.import_switch_catalog import SOURCE
        with self._cursor() as cursor:
            cursor.execute(READ_SQL)
            snapshot = _decode(cursor.fetchone())
            cursor.execute('SELECT tipo_origem,id_origem,codigo_regional FROM operacional.switches '
                           'WHERE fonte=%s AND presente_no_snapshot', (SOURCE,))
            bindings = {}
            for kind, identifier, code in cursor.fetchall():
                key = (kind, identifier)
                if key in bindings:
                    raise SwitchObservationError('conflito')
                bindings[key] = code
            if set(bindings) != {source_identity(name, item) for name, item in snapshot.payload.items()}:
                raise SwitchObservationError('conflito')
        return snapshot, bindings

    def initialize(self, payload, *, verify_source=None):
        if verify_source is not None and not callable(verify_source):
            raise SwitchObservationError('dados_invalidos')
        payload = validate_report(payload)
        with self._cursor(write=True) as cursor:
            cursor.execute('INSERT INTO operacional.switch_observation_runtime (id,version,relatorio) '
                           'VALUES (1,1,%s::jsonb) RETURNING version,revisao,relatorio',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False),))
            snapshot = _decode(cursor.fetchone())
            if snapshot.revision != 1 or snapshot.payload != payload:
                raise SwitchObservationError('conflito')
            self._projection_writer(cursor, payload)
            if verify_source is not None and verify_source() is False:
                raise SwitchObservationError('conflito')
        return snapshot

    def publish(self, updates, *, expected_revision, full_inventory):
        _revision(expected_revision)
        if expected_revision == MAX_REVISION or type(full_inventory) is not bool:
            raise SwitchObservationError('dados_invalidos')
        updates = validate_report(updates)
        with self._cursor(write=True) as cursor:
            cursor.execute(READ_SQL + ' FOR UPDATE')
            current = _decode(cursor.fetchone())
            if current.revision != expected_revision:
                raise SwitchObservationError('conflito')
            payload = merge_publication(current.payload, updates, full_inventory=full_inventory)
            snapshot = self._publish(cursor, payload, expected_revision,
                                     updates=None if full_inventory else updates)
        return snapshot

    def publish_partial(self, updates, *, expected_payload):
        updates, expected_payload = validate_report(updates), validate_report(expected_payload)
        identities = {source_identity(name, item) for name, item in updates.items()}
        def selected(payload):
            return {name: item for name, item in payload.items()
                    if source_identity(name, item) in identities}
        with self._cursor(write=True) as cursor:
            cursor.execute(READ_SQL + ' FOR UPDATE')
            current = _decode(cursor.fetchone())
            if selected(current.payload) != selected(expected_payload):
                raise SwitchObservationError('conflito')
            payload = merge_publication(current.payload, updates, full_inventory=False)
            snapshot = self._publish(cursor, payload, current.revision, updates=updates)
        return snapshot

    def create_local(self, name, record, *, expected_revision):
        _revision(expected_revision)
        updates = validate_report({name: record})
        if record.get('local_only') is not True or record.get('hostid') not in (None, ''):
            raise SwitchObservationError('dados_invalidos')
        with self._cursor(write=True) as cursor:
            cursor.execute(READ_SQL + ' FOR UPDATE')
            current = _decode(cursor.fetchone())
            if current.revision != expected_revision or any(key.casefold() == name.casefold() for key in current.payload):
                raise SwitchObservationError('conflito')
            payload = merge_publication(current.payload, updates, full_inventory=False)
            snapshot = self._publish(cursor, payload, current.revision, updates=updates, reset_local=True)
        return snapshot

    def remove_local(self, name, *, expected_revision):
        _revision(expected_revision)
        if not isinstance(name, str) or not name or name != name.strip():
            raise SwitchObservationError('dados_invalidos')
        with self._cursor(write=True) as cursor:
            cursor.execute(READ_SQL + ' FOR UPDATE')
            current = _decode(cursor.fetchone())
            if current.revision != expected_revision:
                raise SwitchObservationError('conflito')
            if name not in current.payload or current.payload[name].get('local_only') is not True:
                raise SwitchObservationError('dados_invalidos')
            payload = deepcopy(current.payload)
            del payload[name]
            snapshot = self._publish(cursor, payload, current.revision)
        return snapshot

    def _publish(self, cursor, payload, revision, *, updates=None, reset_local=False):
        _revision(revision)
        if revision == MAX_REVISION:
            raise SwitchObservationError('dados_invalidos')
        cursor.execute(UPDATE_SQL, (json.dumps(payload, ensure_ascii=True, allow_nan=False), revision))
        row = cursor.fetchone()
        if row is None:
            raise SwitchObservationError('conflito')
        snapshot = _decode(row)
        if snapshot.revision != revision + 1 or snapshot.payload != payload:
            raise SwitchObservationError('conflito')
        self._projection_writer(cursor, payload, updates=updates, reset_local=reset_local)
        return snapshot


def _project_normalized(cursor, payload, *, updates=None, reset_local=False):
    from services.regional_structure_repository import READ_SQL as REGIONAL_SQL, _decode as decode_structure
    from services.operational_switch_postgres import prepare_switch_snapshot, write_switch_snapshot_in_transaction
    cursor.execute(REGIONAL_SQL)
    regions = decode_structure(cursor.fetchone()).payload
    published = datetime.now(timezone.utc)
    snapshot = prepare_switch_snapshot(payload, regions, published, True, allow_empty=True)
    publication = (snapshot if updates is None else prepare_switch_snapshot(updates, regions, published, False))
    if reset_local and any(row[0] == 'local' and row[5] is None for row in publication.rows):
        raise SwitchObservationError('conflito')
    if write_switch_snapshot_in_transaction(cursor, publication, reset_local=reset_local) != 'sincronizado':
        raise SwitchObservationError('conflito')
    from scripts.database.audit_switch_postgres import COLUMNS
    from scripts.database.import_switch_catalog import SOURCE
    fields = ','.join('host(ip)' if name == 'ip' else name for name in COLUMNS)
    cursor.execute(f'SELECT {fields} FROM operacional.switches WHERE fonte=%s AND presente_no_snapshot', (SOURCE,))
    actual = sorted((tuple(row) for row in cursor.fetchall()), key=lambda row: row[:2])
    if actual != list(snapshot.rows):
        raise SwitchObservationError('conflito')
