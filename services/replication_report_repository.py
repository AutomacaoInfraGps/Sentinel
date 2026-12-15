"""Inactive dual-source replication authority; no AD calls, files or inferred dates."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import json
import os

from scripts.database.audit_replication_sources import FIELDS, TOTAL_FIELDS, _integer

MAX_REVISION = 2**63 - 1
READ_SQL = 'SELECT version,revisao,relatorio FROM operacional.replication_report_runtime WHERE id=1'
PUBLISHED_SQL = 'SELECT version,revisao,relatorio,atualizado_em FROM operacional.replication_report_runtime WHERE id=1'


class ReplicationReportError(RuntimeError):
    def __init__(self, code='indisponivel'):
        self.code = code if code in {'dados_invalidos', 'conflito', 'nao_inicializado'} else 'indisponivel'
        super().__init__('Relatorio SQL de replicacao nao confirmado (' + self.code + '). Sem fallback local.')


@dataclass(frozen=True, repr=False)
class ReportSnapshot:
    revision: int
    payload: object
    stored_at: object = None


def _text(value, limit=8000):
    if value is None:
        return
    if not isinstance(value, str) or len(value) > limit or '\x00' in value:
        raise ReplicationReportError('dados_invalidos')
    try:
        value.encode('utf-8')
    except UnicodeError:
        raise ReplicationReportError('dados_invalidos') from None


def _errors(value):
    if not isinstance(value, list) or len(value) > 10000:
        raise ReplicationReportError('dados_invalidos')
    for item in value:
        if not isinstance(item, str):
            raise ReplicationReportError('dados_invalidos')
        _text(item)


def _document(payload):
    allowed = set(TOTAL_FIELDS) | {'timestamp', 'servidores', 'detalhes', 'erros_operacionais', 'status'}
    if not isinstance(payload, dict) or set(payload) - allowed:
        raise ReplicationReportError('dados_invalidos')
    for key in ('timestamp', 'status'):
        if key in payload:
            _text(payload[key], 200)
    for key in TOTAL_FIELDS:
        if key in payload and (_integer(payload[key]) is None or _integer(payload[key]) > 2**63 - 1):
            raise ReplicationReportError('dados_invalidos')
    native = 'servidores' in payload
    if native:
        if 'detalhes' in payload:
            raise ReplicationReportError('dados_invalidos')
        records = payload['servidores']
        if 'erros_operacionais' in payload:
            _errors(payload['erros_operacionais'])
    else:
        details = payload.get('detalhes')
        if not isinstance(details, dict) or set(details) - {'controladores', 'erros_operacionais'}:
            raise ReplicationReportError('dados_invalidos')
        records = details.get('controladores')
        if 'erros_operacionais' in details:
            _errors(details['erros_operacionais'])
        if 'erros_operacionais' in payload:
            count = payload['erros_operacionais']
            if type(count) is not int or not 0 <= count <= 2**63 - 1:
                raise ReplicationReportError('dados_invalidos')
    if not isinstance(records, list) or len(records) > 10000:
        raise ReplicationReportError('dados_invalidos')
    for record in records:
        if not isinstance(record, dict) or set(record) - set(FIELDS):
            raise ReplicationReportError('dados_invalidos')
        for key, value in record.items():
            if key in {'parceiros', 'falhas', 'erros', 'replicacoes'}:
                if value is not None and (_integer(value) is None or _integer(value) > 2**63 - 1):
                    raise ReplicationReportError('dados_invalidos')
            else:
                _text(value)


def validate_report(payload):
    """Preserve both envelopes, duplicate rows and text dates without reinterpretation."""
    if not isinstance(payload, dict) or set(payload) != {'local', 'publica'}:
        raise ReplicationReportError('dados_invalidos')
    if all(value is None for value in payload.values()):
        raise ReplicationReportError('dados_invalidos')
    for value in payload.values():
        if value is not None:
            _document(value)
    try:
        raw = json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
        if len(raw.encode()) > 8_000_000:
            raise ReplicationReportError('dados_invalidos')
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ReplicationReportError('dados_invalidos') from None
    return deepcopy(payload)


def _revision(value):
    if type(value) is not int or not 1 <= value <= MAX_REVISION:
        raise ReplicationReportError('dados_invalidos')


def _decode(row):
    if row is None:
        raise ReplicationReportError('nao_inicializado')
    if len(row) != 3 or type(row[0]) is not int or row[0] != 1:
        raise ReplicationReportError()
    _revision(row[1])
    return ReportSnapshot(row[1], validate_report(row[2]))


def _default_connection(*, read_only=False):
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        raise ReplicationReportError()
    from services.operational_postgres import connect_collector
    return connect_collector(read_only=read_only)


class ReplicationReportRepository:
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
        except ReplicationReportError:
            raise
        except Exception as error:
            raise ReplicationReportError('conflito' if getattr(error, 'sqlstate', None) == '23505'
                                      else 'indisponivel') from None

    def read(self):
        with self._cursor() as cursor:
            cursor.execute(READ_SQL)
            snapshot = _decode(cursor.fetchone())
        return snapshot

    def read_published(self):
        with self._cursor() as cursor:
            cursor.execute(PUBLISHED_SQL)
            row = cursor.fetchone()
            if row is None:
                raise ReplicationReportError('nao_inicializado')
            if len(row) != 4 or not isinstance(row[3], datetime) or row[3].utcoffset() is None:
                raise ReplicationReportError()
            snapshot = _decode(row[:3])
            return ReportSnapshot(snapshot.revision, snapshot.payload, row[3])

    def initialize(self, payload, *, verify_source=None):
        if verify_source is not None and not callable(verify_source):
            raise ReplicationReportError('dados_invalidos')
        payload = validate_report(payload)
        with self._cursor(write=True) as cursor:
            cursor.execute('INSERT INTO operacional.replication_report_runtime (id,version,relatorio) '
                           'VALUES (1,1,%s::jsonb) RETURNING version,revisao,relatorio',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False),))
            snapshot = _decode(cursor.fetchone())
            if snapshot.revision != 1 or snapshot.payload != payload:
                raise ReplicationReportError('conflito')
            if verify_source is not None and verify_source() is False:
                raise ReplicationReportError('conflito')
        return snapshot

    def save(self, payload, *, expected_revision):
        _revision(expected_revision)
        if expected_revision == MAX_REVISION:
            raise ReplicationReportError('dados_invalidos')
        payload = validate_report(payload)
        with self._cursor(write=True) as cursor:
            cursor.execute('UPDATE operacional.replication_report_runtime '
                           'SET relatorio=%s::jsonb,revisao=revisao+1,atualizado_em=CURRENT_TIMESTAMP '
                           'WHERE id=1 AND version=1 AND revisao=%s '
                           'RETURNING version,revisao,relatorio',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False), expected_revision))
            row = cursor.fetchone()
            if row is None:
                raise ReplicationReportError('conflito')
            snapshot = _decode(row)
            if snapshot.revision != expected_revision + 1 or snapshot.payload != payload:
                raise ReplicationReportError('conflito')
        return snapshot
