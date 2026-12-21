"""Inactive native firmware inventory authority. No jobs, files or equipment I/O."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import json
import os

from scripts.database.audit_switch_firmware_inventory_source import summarize

MAX_REVISION = 2**63 - 1
READ_SQL = 'SELECT version,revisao,registros FROM operacional.switch_firmware_inventory_runtime WHERE id=1'


class FirmwareInventoryError(RuntimeError):
    def __init__(self, code='indisponivel'):
        self.code = code if code in {'dados_invalidos', 'conflito', 'nao_inicializado'} else 'indisponivel'
        super().__init__('Inventario SQL de firmware nao confirmado (' + self.code + ').')


@dataclass(frozen=True, repr=False)
class InventorySnapshot:
    revision: int
    payload: list


def validate_inventory(payload):
    try:
        report = summarize(payload)
        if not report['validacao_completa_confirmada']:
            raise ValueError()
        raw = json.dumps(payload, ensure_ascii=True, allow_nan=False)
        if len(raw.encode()) > 16_000_000:
            raise ValueError()
    except (ValueError, TypeError, OverflowError, RecursionError, UnicodeError):
        raise FirmwareInventoryError('dados_invalidos') from None
    return deepcopy(payload)


def _decode(row):
    if row is None:
        raise FirmwareInventoryError('nao_inicializado')
    if (len(row) != 3 or type(row[0]) is not int or row[0] != 1
            or type(row[1]) is not int or not 1 <= row[1] <= MAX_REVISION):
        raise FirmwareInventoryError('dados_invalidos')
    return InventorySnapshot(row[1], validate_inventory(row[2]))


def _time(record):
    return datetime.fromisoformat(record['checked_at_utc'].replace('Z', '+00:00'))


def merge_identity(payload, incoming):
    """Update only the exact native host; do not alias names, IPs or Zabbix IDs."""
    incoming = validate_inventory([incoming])[0]
    result = deepcopy(payload)
    for index, old in enumerate(result):
        if old['host'] != incoming['host']:
            continue
        if _time(incoming) < _time(old):
            raise FirmwareInventoryError('conflito')
        # Same model rule as the existing SQLite producer. Other columns use
        # the new consultation, independently of connectivity or update jobs.
        if len(incoming['model']) < len(old['model']):
            incoming['model'] = old['model']
        if _time(incoming) == _time(old) and incoming != old:
            raise FirmwareInventoryError('conflito')
        result[index] = incoming
        return validate_inventory(result)
    result.append(incoming)
    return validate_inventory(result)


def _default_connection(*, read_only=False):
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        raise FirmwareInventoryError()
    from services.operational_postgres import connect_collector
    return connect_collector(read_only=read_only)


class FirmwareInventoryRepository:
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
                        from services.switch_firmware_inventory_write_guard import lock_firmware_inventory_writes
                        lock_firmware_inventory_writes(cursor)
                    yield cursor
        except FirmwareInventoryError:
            raise
        except Exception as error:
            raise FirmwareInventoryError('conflito' if getattr(error, 'sqlstate', None) == '23505'
                                         else 'indisponivel') from None

    def read(self):
        with self._cursor() as cursor:
            cursor.execute(READ_SQL)
            result = _decode(cursor.fetchone())
        return result

    def initialize(self, payload, *, verify_source):
        payload = validate_inventory(payload)
        if not callable(verify_source):
            raise FirmwareInventoryError('dados_invalidos')
        with self._cursor(write=True) as cursor:
            cursor.execute('INSERT INTO operacional.switch_firmware_inventory_runtime (id,version,registros) '
                           'VALUES (1,1,%s::jsonb) RETURNING version,revisao,registros',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False),))
            result = _decode(cursor.fetchone())
            if result.revision != 1 or result.payload != payload or verify_source() is not True:
                raise FirmwareInventoryError('conflito')
        return result

    def record_identity(self, incoming):
        incoming = validate_inventory([incoming])[0]
        with self._cursor(write=True) as cursor:
            cursor.execute(READ_SQL + ' FOR UPDATE')
            previous = _decode(cursor.fetchone())
            payload = merge_identity(previous.payload, incoming)
            if payload == previous.payload:
                return previous
            if previous.revision == MAX_REVISION:
                raise FirmwareInventoryError('conflito')
            cursor.execute('UPDATE operacional.switch_firmware_inventory_runtime '
                'SET registros=%s::jsonb,revisao=revisao+1,atualizado_em=CURRENT_TIMESTAMP '
                'WHERE id=1 AND version=1 AND revisao=%s RETURNING version,revisao,registros',
                (json.dumps(payload, ensure_ascii=True, allow_nan=False), previous.revision))
            row = cursor.fetchone()
            if row is None:
                raise FirmwareInventoryError('conflito')
            result = _decode(row)
            if result.revision != previous.revision + 1 or result.payload != payload:
                raise FirmwareInventoryError('conflito')
        return result
