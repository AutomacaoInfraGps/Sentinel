"""Inactive SQL repository for switch metadata; no inventory, files or jobs."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
import json
import math
import os

from core.environment_loader import SECRET_FIELD_NAMES

MAX_REVISION = 2**63 - 1
READ_SQL = 'SELECT version,revisao,metadados FROM operacional.switch_metadata_runtime WHERE id=1'
FORBIDDEN_FIELDS = frozenset(SECRET_FIELD_NAMES) | {
    'credential_ref', 'access_token', 'authorization', 'snmp_community', 'comunidade',
}


class SwitchMetadataError(RuntimeError):
    def __init__(self, code='indisponivel'):
        self.code = code if code in {'dados_invalidos', 'conflito', 'nao_inicializado'} else 'indisponivel'
        super().__init__('Metadados SQL de switches nao confirmados (' + self.code + '). Sem fallback local.')


@dataclass(frozen=True, repr=False)
class MetadataSnapshot:
    revision: int
    payload: dict


def _tree(value, depth=0):
    if depth > 32:
        raise SwitchMetadataError('dados_invalidos')
    if isinstance(value, dict):
        for key, item in value.items():
            if (not isinstance(key, str) or '\x00' in key
                    or key.strip().casefold() in FORBIDDEN_FIELDS):
                raise SwitchMetadataError('dados_invalidos')
            _tree(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _tree(item, depth + 1)
    elif value is not None:
        if (type(value) not in (str, int, float, bool)
                or isinstance(value, str) and '\x00' in value
                or type(value) is float and not math.isfinite(value)):
            raise SwitchMetadataError('dados_invalidos')


def validate_metadata(payload):
    """Preserve exact keys and records; never merge hostid and host aliases."""
    if not isinstance(payload, dict):
        raise SwitchMetadataError('dados_invalidos')
    _tree(payload)
    for key, record in payload.items():
        if (not key or key != key.strip() or len(key) > 1000 or not isinstance(record, dict)
                or 'is_core' in record and type(record['is_core']) is not bool):
            raise SwitchMetadataError('dados_invalidos')
    try:
        raw = json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
        if len(raw.encode('utf-8')) > 8_000_000:
            raise SwitchMetadataError('dados_invalidos')
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise SwitchMetadataError('dados_invalidos') from None
    return deepcopy(payload)


def _revision(value):
    if type(value) is not int or not 1 <= value <= MAX_REVISION:
        raise SwitchMetadataError('dados_invalidos')


def _decode(row):
    if row is None:
        raise SwitchMetadataError('nao_inicializado')
    if len(row) != 3 or type(row[0]) is not int or row[0] != 1:
        raise SwitchMetadataError()
    _revision(row[1])
    return MetadataSnapshot(row[1], validate_metadata(row[2]))


def _default_connection(*, read_only=False):
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        raise SwitchMetadataError()
    from services.operational_postgres import connect_collector
    return connect_collector(read_only=read_only)


class SwitchMetadataRepository:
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
                    yield cursor
        except SwitchMetadataError:
            raise
        except Exception as error:
            raise SwitchMetadataError('conflito' if getattr(error, 'sqlstate', None) == '23505'
                                      else 'indisponivel') from None

    def read(self):
        with self._cursor() as cursor:
            cursor.execute(READ_SQL)
            snapshot = _decode(cursor.fetchone())
        return snapshot

    def initialize(self, payload, *, verify_source=None):
        if verify_source is not None and not callable(verify_source):
            raise SwitchMetadataError('dados_invalidos')
        payload = validate_metadata(payload)
        with self._cursor(write=True) as cursor:
            cursor.execute('INSERT INTO operacional.switch_metadata_runtime (id,version,metadados) '
                           'VALUES (1,1,%s::jsonb) RETURNING version,revisao,metadados',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False),))
            snapshot = _decode(cursor.fetchone())
            if snapshot.revision != 1 or snapshot.payload != payload:
                raise SwitchMetadataError('conflito')
            if verify_source is not None and verify_source() is False:
                raise SwitchMetadataError('conflito')
        return snapshot

    def save(self, payload, *, expected_revision):
        _revision(expected_revision)
        if expected_revision == MAX_REVISION:
            raise SwitchMetadataError('dados_invalidos')
        payload = validate_metadata(payload)
        with self._cursor(write=True) as cursor:
            cursor.execute('UPDATE operacional.switch_metadata_runtime '
                           'SET metadados=%s::jsonb,revisao=revisao+1,atualizado_em=CURRENT_TIMESTAMP '
                           'WHERE id=1 AND version=1 AND revisao=%s '
                           'RETURNING version,revisao,metadados',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False), expected_revision))
            row = cursor.fetchone()
            if row is None:
                raise SwitchMetadataError('conflito')
            snapshot = _decode(row)
            if snapshot.revision != expected_revision + 1 or snapshot.payload != payload:
                raise SwitchMetadataError('conflito')
        return snapshot
