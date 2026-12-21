"""Inactive metadata-only certificate report authority; no files, keys or collection."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import json
import os

from scripts.database.audit_certificate_sources import ALIASES

MAX_REVISION = 2**63 - 1
READ_SQL = 'SELECT version,revisao,relatorio FROM operacional.certificate_report_runtime WHERE id=1'
PUBLISHED_SQL = 'SELECT version,revisao,relatorio,atualizado_em FROM operacional.certificate_report_runtime WHERE id=1'


class CertificateReportError(RuntimeError):
    def __init__(self, code='indisponivel'):
        self.code = code if code in {'dados_invalidos', 'conflito', 'nao_inicializado'} else 'indisponivel'
        super().__init__('Relatorio SQL de certificados nao confirmado (' + self.code + '). Sem fallback local.')


@dataclass(frozen=True, repr=False)
class ReportSnapshot:
    revision: int
    payload: object
    stored_at: object = None


def validate_report(payload):
    """Keep aliases, envelope and record order; accept metadata only."""
    if not isinstance(payload, (dict, list)):
        raise CertificateReportError('dados_invalidos')
    records = [payload] if isinstance(payload, dict) else payload
    allowed = {key for pair in ALIASES.values() for key in pair}
    for record in records:
        if not isinstance(record, dict) or set(record) - allowed:
            raise CertificateReportError('dados_invalidos')
        for key, value in record.items():
            limit = 4000 if key in ('subject', 'Subject', 'issuer', 'Issuer') else 200
            if value is not None and (not isinstance(value, str) or '\x00' in value or len(value) > limit):
                raise CertificateReportError('dados_invalidos')
            if isinstance(value, str):
                try:
                    value.encode('utf-8')
                except UnicodeError:
                    raise CertificateReportError('dados_invalidos') from None
        for lower, upper in ALIASES.values():
            if record.get(lower) and record.get(upper) and record[lower] != record[upper]:
                raise CertificateReportError('dados_invalidos')
    try:
        raw = json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
        if len(raw.encode()) > 8_000_000:
            raise CertificateReportError('dados_invalidos')
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise CertificateReportError('dados_invalidos') from None
    return deepcopy(payload)


def _revision(value):
    if type(value) is not int or not 1 <= value <= MAX_REVISION:
        raise CertificateReportError('dados_invalidos')


def _decode(row):
    if row is None:
        raise CertificateReportError('nao_inicializado')
    if len(row) != 3 or type(row[0]) is not int or row[0] != 1:
        raise CertificateReportError()
    _revision(row[1])
    return ReportSnapshot(row[1], validate_report(row[2]))


def _default_connection(*, read_only=False):
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        raise CertificateReportError()
    from services.operational_postgres import connect_collector
    return connect_collector(read_only=read_only)


class CertificateReportRepository:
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
        except CertificateReportError:
            raise
        except Exception as error:
            raise CertificateReportError('conflito' if getattr(error, 'sqlstate', None) == '23505'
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
                raise CertificateReportError('nao_inicializado')
            if len(row) != 4 or not isinstance(row[3], datetime) or row[3].utcoffset() is None:
                raise CertificateReportError()
            snapshot = _decode(row[:3])
            return ReportSnapshot(snapshot.revision, snapshot.payload, row[3])

    def initialize(self, payload, *, verify_source=None):
        if verify_source is not None and not callable(verify_source):
            raise CertificateReportError('dados_invalidos')
        payload = validate_report(payload)
        with self._cursor(write=True) as cursor:
            cursor.execute('INSERT INTO operacional.certificate_report_runtime (id,version,relatorio) '
                           'VALUES (1,1,%s::jsonb) RETURNING version,revisao,relatorio',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False),))
            snapshot = _decode(cursor.fetchone())
            if snapshot.revision != 1 or snapshot.payload != payload:
                raise CertificateReportError('conflito')
            if verify_source is not None and verify_source() is False:
                raise CertificateReportError('conflito')
        return snapshot

    def save(self, payload, *, expected_revision):
        _revision(expected_revision)
        if expected_revision == MAX_REVISION:
            raise CertificateReportError('dados_invalidos')
        payload = validate_report(payload)
        with self._cursor(write=True) as cursor:
            cursor.execute('UPDATE operacional.certificate_report_runtime '
                           'SET relatorio=%s::jsonb,revisao=revisao+1,atualizado_em=CURRENT_TIMESTAMP '
                           'WHERE id=1 AND version=1 AND revisao=%s '
                           'RETURNING version,revisao,relatorio',
                           (json.dumps(payload, ensure_ascii=True, allow_nan=False), expected_revision))
            row = cursor.fetchone()
            if row is None:
                raise CertificateReportError('conflito')
            snapshot = _decode(row)
            if snapshot.revision != expected_revision + 1 or snapshot.payload != payload:
                raise CertificateReportError('conflito')
        return snapshot
