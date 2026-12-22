"""Inactive atomic authority for regional bindings, discoveries and administrative audit."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import os

MAX_BYTES = 16 * 1024**2
MAX_REVISION = 2**63-1
READ_SQL = 'SELECT version,revisao,estado FROM operacional.regional_access_runtime WHERE id=1'


class RegionalAccessError(RuntimeError):
    def __init__(self, code='indisponivel'):
        self.code = code if code in {'dados_invalidos', 'conflito', 'nao_inicializado'} else 'indisponivel'
        super().__init__('Permissoes regionais SQL nao confirmadas ('+self.code+').')


@dataclass(frozen=True, repr=False)
class AccessSnapshot:
    revision: int
    payload: dict


def text(value, *, required=False):
    if value is None and not required:
        return
    if not isinstance(value, str) or '\x00' in value or required and not value.strip():
        raise RegionalAccessError('dados_invalidos')
    try:
        value.encode('utf-8')
    except UnicodeError:
        raise RegionalAccessError('dados_invalidos') from None


def record(value, allowed):
    if not isinstance(value, dict) or set(value)-set(allowed):
        raise RegionalAccessError('dados_invalidos')


def links(value):
    if not isinstance(value, dict):
        raise RegionalAccessError('dados_invalidos')
    for group, codes in value.items():
        text(group, required=True)
        if not isinstance(codes, list):
            raise RegionalAccessError('dados_invalidos')
        for code in codes:
            text(code, required=True)
        # Duplicate entries remain data, not additional grants. Never merge them.


def validate(payload):
    if not isinstance(payload, dict) or set(payload) != {'base', 'mappings', 'discovered', 'audit'}:
        raise RegionalAccessError('dados_invalidos')
    links(payload['base'])
    if not payload['base']:
        raise RegionalAccessError('dados_invalidos')
    mapping, discovered, audit = (payload[key] for key in ('mappings', 'discovered', 'audit'))
    record(mapping, ('mappings', 'excluded', 'updated_at'))
    for key in ('mappings', 'excluded'):
        if key in mapping:
            links(mapping[key])
    record(discovered, ('groups', 'updated_at'))
    groups = discovered.get('groups', {})
    if not isinstance(groups, dict):
        raise RegionalAccessError('dados_invalidos')
    for group, item in groups.items():
        text(group, required=True)
        record(item, ('status', 'first_seen', 'last_seen', 'approved_at', 'approved_regional'))
        for value in item.values():
            text(value)
        if 'status' in item and item['status'] not in ('pending', 'approved'):
            raise RegionalAccessError('dados_invalidos')
    record(audit, ('events', 'updated_at'))
    events = audit.get('events', [])
    if not isinstance(events, list):
        raise RegionalAccessError('dados_invalidos')
    for event in events:
        record(event, ('timestamp', 'actor', 'actor_display', 'source_ip', 'action',
                       'group', 'old_regional', 'new_regional'))
        for value in event.values():
            text(value)
        if event.get('action') not in ('add', 'update', 'delete', 'restore'):
            raise RegionalAccessError('dados_invalidos')
    for source in (mapping, discovered, audit):
        if 'updated_at' in source:
            text(source['updated_at'])
    try:
        if len(json.dumps(payload, ensure_ascii=True, allow_nan=False).encode()) > MAX_BYTES:
            raise RegionalAccessError('dados_invalidos')
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise RegionalAccessError('dados_invalidos') from None
    return deepcopy(payload)


def public_digest(payload):
    projection = validate(payload)
    for event in projection['audit'].get('events', []):
        for field in ('actor', 'actor_display', 'source_ip'):
            event.pop(field, None)
    return hashlib.sha256(json.dumps(projection, ensure_ascii=True, sort_keys=True,
                                     separators=(',', ':')).encode()).hexdigest()


def revision(value):
    if type(value) is not int or not 1 <= value <= MAX_REVISION:
        raise RegionalAccessError('dados_invalidos')


def decode(row):
    if row is None:
        raise RegionalAccessError('nao_inicializado')
    if len(row) != 3 or type(row[0]) is not int or row[0] != 1:
        raise RegionalAccessError()
    revision(row[1])
    return AccessSnapshot(row[1], validate(row[2]))


def connection(*, read_only=False):
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL' or
            os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        raise RegionalAccessError()
    from services.operational_postgres import connect_collector
    return connect_collector(read_only=read_only)


class RegionalAccessRepository:
    def __init__(self, *, connection_factory=None, identity_validator=None):
        self.factory = connection_factory or connection
        self.identity = identity_validator

    @contextmanager
    def cursor(self, *, write=False):
        try:
            from services.operational_postgres import _identity
            with self.factory(read_only=not write) as db:
                with db.cursor() as cursor:
                    cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED' if write else
                                   'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                    cursor.execute("SET LOCAL lock_timeout='2s'")
                    cursor.execute("SET LOCAL statement_timeout='5s'")
                    (self.identity or _identity)(cursor)
                    yield cursor
        except RegionalAccessError:
            raise
        except Exception as error:
            raise RegionalAccessError('conflito' if getattr(error, 'sqlstate', None) == '23505'
                                      else 'indisponivel') from None

    def read(self):
        with self.cursor() as cursor:
            cursor.execute(READ_SQL)
            snapshot = decode(cursor.fetchone())
        return snapshot

    def initialize(self, payload, *, verify_source=None):
        if verify_source is not None and not callable(verify_source):
            raise RegionalAccessError('dados_invalidos')
        payload = validate(payload)
        with self.cursor(write=True) as cursor:
            cursor.execute('INSERT INTO operacional.regional_access_runtime (id,version,estado) '
                           'VALUES (1,1,%s::jsonb) RETURNING version,revisao,estado',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False),))
            snapshot = decode(cursor.fetchone())
            if snapshot.revision != 1 or snapshot.payload != payload:
                raise RegionalAccessError('conflito')
            if verify_source is not None and verify_source() is False:
                raise RegionalAccessError('conflito')
        return snapshot

    def save(self, payload, *, expected_revision):
        revision(expected_revision)
        if expected_revision == MAX_REVISION:
            raise RegionalAccessError('dados_invalidos')
        payload = validate(payload)
        with self.cursor(write=True) as cursor:
            cursor.execute('UPDATE operacional.regional_access_runtime '
                           'SET estado=%s::jsonb,revisao=revisao+1,atualizado_em=CURRENT_TIMESTAMP '
                           'WHERE id=1 AND version=1 AND revisao=%s RETURNING version,revisao,estado',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False), expected_revision))
            row = cursor.fetchone()
            if row is None:
                raise RegionalAccessError('conflito')
            snapshot = decode(row)
            if snapshot.revision != expected_revision+1 or snapshot.payload != payload:
                raise RegionalAccessError('conflito')
        return snapshot
