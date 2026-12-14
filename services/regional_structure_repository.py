"""Inactive SQL aggregate for the shared regional structure. No files or secret resolution."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
import json
import math
import os

from core.environment_loader import is_credential_reference


SECRET_FIELDS = frozenset({'senha', 'password', 'secret', 'token', 'access_token',
                           'refresh_token', 'client_secret', 'private_key', 'community',
                           'comunidade', 'snmp_community', 'api_key', 'authorization'})
MAX_REVISION = 2**63 - 1
READ_SQL = 'SELECT version,revisao,estrutura FROM operacional.estrutura_regional_runtime WHERE id=1'


class RegionalStructureError(RuntimeError):
    def __init__(self, code='indisponivel'):
        self.code = code if code in {'dados_invalidos', 'conflito', 'nao_inicializado'} else 'indisponivel'
        super().__init__('Estrutura regional SQL nao confirmada (' + self.code + '). Sem fallback local.')


@dataclass(frozen=True, repr=False)
class StructureSnapshot:
    revision: int
    payload: dict


def _identifier(value, maximum=240):
    if (not isinstance(value, str) or not value or value != value.strip()
            or len(value) > maximum or '\x00' in value):
        raise RegionalStructureError('dados_invalidos')


def _validate_tree(value, depth=0):
    if depth > 32:
        raise RegionalStructureError('dados_invalidos')
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or '\x00' in key:
                raise RegionalStructureError('dados_invalidos')
            if key.casefold() in SECRET_FIELDS and item is not None and item != '':
                if not is_credential_reference(item):
                    raise RegionalStructureError('dados_invalidos')
                _identifier(item['credential_ref'], 2000)
            _validate_tree(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _validate_tree(item, depth + 1)
    elif value is not None:
        if type(value) not in (str, int, float, bool):
            raise RegionalStructureError('dados_invalidos')
        if isinstance(value, str) and '\x00' in value:
            raise RegionalStructureError('dados_invalidos')
        if type(value) is float and not math.isfinite(value):
            raise RegionalStructureError('dados_invalidos')


def validate_structure(payload):
    """Preserve fields/order of lists; never infer identities, dates or regional links."""
    if (not isinstance(payload, dict) or not isinstance(payload.get('regionais'), dict)
            or not isinstance(payload.get('configuracao', {}), dict)):
        raise RegionalStructureError('dados_invalidos')
    _validate_tree(payload)
    for code, regional in payload['regionais'].items():
        _identifier(code, 120)
        if not isinstance(regional, dict):
            raise RegionalStructureError('dados_invalidos')
        for field in ('servidores', 'links', 'links_internet_auto'):
            if field not in regional:
                continue
            items = regional[field]
            if not isinstance(items, list):
                raise RegionalStructureError('dados_invalidos')
            identifiers = set()
            for item in items:
                if not isinstance(item, dict):
                    raise RegionalStructureError('dados_invalidos')
                if 'id' in item:
                    _identifier(item['id'])
                    if item['id'] in identifiers:
                        raise RegionalStructureError('dados_invalidos')
                    identifiers.add(item['id'])
    try:
        encoded = json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
        if len(encoded.encode('utf-8')) > 8_000_000:
            raise RegionalStructureError('dados_invalidos')
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise RegionalStructureError('dados_invalidos') from None
    return deepcopy(payload)


def _revision(value):
    if type(value) is not int or not 1 <= value <= MAX_REVISION:
        raise RegionalStructureError('dados_invalidos')


def _decode(row):
    if row is None:
        raise RegionalStructureError('nao_inicializado')
    if len(row) != 3 or type(row[0]) is not int or row[0] != 1:
        raise RegionalStructureError()
    _revision(row[1])
    return StructureSnapshot(row[1], validate_structure(row[2]))


def _default_connection(*, read_only=False):
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        raise RegionalStructureError()
    from services.operational_postgres import connect_collector
    return connect_collector(read_only=read_only)


def _server_projection(payload):
    from scripts.database.import_firewall_cache import ImportErrorSafe
    from services.operational_postgres import SnapshotError
    from services.operational_server_postgres import prepare_server_snapshot
    try:
        return prepare_server_snapshot(payload, allow_empty_regionals=True)
    except (SnapshotError, ImportErrorSafe, ValueError, TypeError):
        raise RegionalStructureError('dados_invalidos') from None


def _synchronize_servers(cursor, snapshot):
    from services.operational_server_postgres import write_server_snapshot_in_transaction
    if write_server_snapshot_in_transaction(cursor, snapshot, require_write=True) != 'sincronizado':
        # A skipped shadow publication cannot confirm an authoritative aggregate write.
        raise RegionalStructureError('conflito')


def _link_projection(payload, published_at):
    from services.operational_link_postgres import prepare_link_snapshot
    try:
        return prepare_link_snapshot(payload, published_at, allow_no_observations=True)
    except ValueError:
        raise RegionalStructureError('dados_invalidos') from None


def _synchronize_links(cursor, snapshot):
    if snapshot is not None:
        from services.operational_link_postgres import write_link_snapshot_in_transaction
        write_link_snapshot_in_transaction(cursor, snapshot)


class RegionalStructureRepository:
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
                        from services.regional_structure_write_guard import lock_regional_writes
                        lock_regional_writes(cursor)
                    yield cursor
        except RegionalStructureError:
            raise
        except Exception as exc:
            raise RegionalStructureError('conflito' if getattr(exc, 'sqlstate', None) == '23505'
                                         else 'indisponivel') from None

    def read(self):
        with self._cursor() as cursor:
            cursor.execute(READ_SQL)
            result = _decode(cursor.fetchone())
        return result

    def initialize(self, payload, *, verify_source=None):
        if verify_source is not None and not callable(verify_source):
            raise RegionalStructureError('dados_invalidos')
        payload = validate_structure(payload)
        projection = _server_projection(payload)
        links = _link_projection(payload, projection.published_at)
        with self._cursor(write=True) as cursor:
            cursor.execute('INSERT INTO operacional.estrutura_regional_runtime (id,version,estrutura) '
                           'VALUES (1,1,%s::jsonb) RETURNING version,revisao,estrutura',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False),))
            result = _decode(cursor.fetchone())
            if result.revision != 1 or result.payload != payload:
                raise RegionalStructureError('conflito')
            _synchronize_servers(cursor, projection)
            _synchronize_links(cursor, links)
            if verify_source is not None:
                verify_source()
        return result

    def save(self, payload, *, expected_revision):
        _revision(expected_revision)
        if expected_revision == MAX_REVISION:
            raise RegionalStructureError('dados_invalidos')
        payload = validate_structure(payload)
        projection = _server_projection(payload)
        links = _link_projection(payload, projection.published_at)
        with self._cursor(write=True) as cursor:
            # One conditional update serializes writers and rejects stale aggregate snapshots.
            cursor.execute('UPDATE operacional.estrutura_regional_runtime '
                           'SET estrutura=%s::jsonb,revisao=revisao+1,atualizado_em=CURRENT_TIMESTAMP '
                           'WHERE id=1 AND version=1 AND revisao=%s '
                           'RETURNING version,revisao,estrutura',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False), expected_revision))
            row = cursor.fetchone()
            if row is None:
                raise RegionalStructureError('conflito')
            result = _decode(row)
            if result.revision != expected_revision + 1 or result.payload != payload:
                raise RegionalStructureError('conflito')
            _synchronize_servers(cursor, projection)
            _synchronize_links(cursor, links)
        return result
