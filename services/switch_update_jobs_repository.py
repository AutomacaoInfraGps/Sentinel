"""Inactive normalized firmware jobs authority. No scheduler, devices, vault or file operations."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import os
import re

from scripts.database.audit_switch_update_jobs_source import FIELDS, DATE_FIELDS, STATUSES

MAX_ROWS = 100000
MAX_INTEGER = 2**63 - 1
LOCK = (1179995906, 51)
READ_MARKER = 'SELECT version,revisao,last_attempt_id FROM operacional.switch_update_jobs_runtime WHERE id=1'
TABLES = {
    'jobs': 'switch_update_jobs',
    'attempts': 'switch_update_job_attempts',
    'drafts': 'switch_update_firmware_drafts',
}
COLUMNS = {
    'jobs': tuple('username_ref' if key == 'username' else 'credential_ref' if key == 'credential_blob' else key
                  for key in FIELDS['scheduled_updates']),
    'attempts': FIELDS['switch_update_attempts'],
    'drafts': FIELDS['firmware_drafts'],
}
SOURCE_TABLE = {'jobs': 'scheduled_updates', 'attempts': 'switch_update_attempts', 'drafts': 'firmware_drafts'}
INTEGER_FIELDS = {'percent', 'attempt_count', 'max_attempts', 'is_core', 'attempt_number'}
NULLABLE = {
    'jobs': {'credential_ref', 'username_ref', 'firmware_path', 'error', 'started_at_utc',
             'finished_at_utc', 'log_relative_path', 'result_code'},
    'attempts': {'finished_at_utc', 'result_code', 'message', 'log_relative_path'},
    'drafts': set(),
}
IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}')


class SwitchJobsError(RuntimeError):
    def __init__(self, code='indisponivel'):
        self.code = code if code in {'dados_invalidos', 'conflito', 'nao_inicializado',
                                    'fonte_ativa', 'credenciais_pendentes', 'limite_leitura'} else 'indisponivel'
        super().__init__('Persistencia de agendamentos nao confirmada (' + self.code + ').')


def reference(job_id, kind):
    if not isinstance(job_id, str) or not IDENTIFIER.fullmatch(job_id) or kind not in ('username', 'password'):
        raise SwitchJobsError('dados_invalidos')
    return 'sentinel/switch-updates/job/' + job_id + '/' + kind


def validate_payload(value):
    if (not isinstance(value, dict) or set(value) != {'version', 'jobs', 'attempts', 'drafts', 'last_attempt_id'}
            or type(value['version']) is not int or value['version'] != 1
            or type(value['last_attempt_id']) is not int or not 0 <= value['last_attempt_id'] <= MAX_INTEGER):
        raise SwitchJobsError('dados_invalidos')
    seen = {}
    for group, columns in COLUMNS.items():
        rows = value[group]
        if not isinstance(rows, list) or len(rows) > MAX_ROWS:
            raise SwitchJobsError('dados_invalidos')
        identities = set()
        for row in rows:
            if not isinstance(row, dict) or set(row) != set(columns):
                raise SwitchJobsError('dados_invalidos')
            identifier = row['id']
            if group == 'attempts':
                valid = type(identifier) is int and 1 <= identifier <= value['last_attempt_id']
            else:
                valid = isinstance(identifier, str) and IDENTIFIER.fullmatch(identifier)
            if not valid or identifier in identities:
                raise SwitchJobsError('dados_invalidos')
            identities.add(identifier)
            for key, item in row.items():
                if key == 'id':
                    continue
                if key in INTEGER_FIELDS:
                    if type(item) is not int or not 0 <= item <= MAX_INTEGER:
                        raise SwitchJobsError('dados_invalidos')
                elif item is None:
                    if key not in NULLABLE[group]:
                        raise SwitchJobsError('dados_invalidos')
                elif not isinstance(item, str) or '\x00' in item or len(item) > 16000:
                    raise SwitchJobsError('dados_invalidos')
            for key in DATE_FIELDS[SOURCE_TABLE[group]]:
                item = row[key]
                required = key in ('created_at_utc', 'scheduled_at_utc', 'expires_at_utc') or (
                    group == 'attempts' and key == 'started_at_utc')
                if item is None:
                    if required:
                        raise SwitchJobsError('dados_invalidos')
                    continue
                try:
                    if len(item) <= 10 or datetime.fromisoformat(item.replace('Z', '+00:00')).utcoffset() is None:
                        raise ValueError()
                except (TypeError, ValueError):
                    raise SwitchJobsError('dados_invalidos') from None
            if group in ('jobs', 'attempts') and row['status'] not in STATUSES:
                raise SwitchJobsError('dados_invalidos')
            if group == 'jobs':
                if (not row['owner'] or not 0 <= row['percent'] <= 100 or row['is_core'] not in (0, 1)
                        or not 1 <= row['max_attempts'] <= 5 or row['attempt_count'] > row['max_attempts']):
                    raise SwitchJobsError('dados_invalidos')
                for column, kind in (('username_ref', 'username'), ('credential_ref', 'password')):
                    if row[column] is not None and row[column] != reference(identifier, kind):
                        raise SwitchJobsError('dados_invalidos')
            if group == 'attempts' and row['attempt_number'] < 1:
                raise SwitchJobsError('dados_invalidos')
        seen[group] = identities
    attempt_keys = set()
    for attempt in value['attempts']:
        key = (attempt['schedule_id'], attempt['attempt_number'])
        if attempt['schedule_id'] not in seen['jobs'] or key in attempt_keys:
            raise SwitchJobsError('dados_invalidos')
        attempt_keys.add(key)
    try:
        if len(json.dumps(value, ensure_ascii=True, allow_nan=False).encode()) > 32_000_000:
            raise ValueError()
    except (ValueError, TypeError, OverflowError):
        raise SwitchJobsError('dados_invalidos') from None
    result = deepcopy(value)
    for group in COLUMNS:
        result[group].sort(key=lambda row: row['id'])
    return result


def public_digest(value):
    """Public review digest intentionally excludes arbitrary messages and access values."""
    payload = validate_payload(value)
    jobs = [{key: row[key] for key in ('id', 'owner', 'status', 'created_at_utc', 'scheduled_at_utc',
             'started_at_utc', 'finished_at_utc', 'attempt_count', 'max_attempts', 'username_ref', 'credential_ref')}
            for row in payload['jobs']]
    attempts = [{key: row[key] for key in ('id', 'schedule_id', 'attempt_number', 'status',
                 'started_at_utc', 'finished_at_utc')} for row in payload['attempts']]
    draft_ids = [row['id'] for row in payload['drafts']]
    raw = json.dumps((jobs, attempts, draft_ids, payload['last_attempt_id']), sort_keys=True,
                     ensure_ascii=True, separators=(',', ':')).encode()
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True, repr=False)
class JobsSnapshot:
    revision: int
    payload: dict = field(repr=False)


def _default_connection(*, read_only=False):
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        raise SwitchJobsError()
    from services.operational_postgres import connect_collector
    return connect_collector(read_only=read_only)


def _read(cursor):
    cursor.execute(READ_MARKER)
    marker = cursor.fetchone()
    if marker is None:
        raise SwitchJobsError('nao_inicializado')
    if (len(marker) != 3 or type(marker[0]) is not int or marker[0] != 1
            or type(marker[1]) is not int or not 1 <= marker[1] <= MAX_INTEGER):
        raise SwitchJobsError('dados_invalidos')
    payload = {'version': 1, 'last_attempt_id': marker[2]}
    for group, table in TABLES.items():
        cursor.execute('SELECT ' + ','.join(COLUMNS[group]) + ' FROM operacional.' + table + ' ORDER BY id')
        values = cursor.fetchall()
        if any(len(row) != len(COLUMNS[group]) for row in values):
            raise SwitchJobsError('dados_invalidos')
        payload[group] = [dict(zip(COLUMNS[group], row)) for row in values]
    return JobsSnapshot(marker[1], validate_payload(payload))


class SwitchUpdateJobsRepository:
    def __init__(self, *, connection_factory=None, identity_validator=None):
        self.connection_factory = connection_factory or _default_connection
        self.identity_validator = identity_validator

    @contextmanager
    def _cursor(self, *, write=False):
        try:
            from services.operational_postgres import _identity
            with self.connection_factory(read_only=not write) as connection:
                with connection.cursor() as cursor:
                    cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED' if write else
                                   'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                    cursor.execute("SET LOCAL lock_timeout='2s'")
                    cursor.execute("SET LOCAL statement_timeout='10s'")
                    (self.identity_validator or _identity)(cursor)
                    if write:
                        cursor.execute('SELECT pg_advisory_xact_lock(%s,%s)', LOCK)
                    yield cursor
        except SwitchJobsError:
            raise
        except Exception as error:
            sqlstate = getattr(error, 'sqlstate', None)
            safe = SwitchJobsError('conflito' if sqlstate in ('23505', '23503') else 'indisponivel')
            safe.sqlstate = sqlstate if isinstance(sqlstate, str) and re.fullmatch('[0-9A-Z]{5}', sqlstate) else None
            raise safe from None

    def read(self):
        with self._cursor() as cursor:
            return _read(cursor)

    def initialize(self, payload, *, verify_source, verify_references):
        payload = validate_payload(payload)
        if not callable(verify_source) or not callable(verify_references):
            raise SwitchJobsError('dados_invalidos')
        # Initial cutover is restricted to a closed-history snapshot, as observed on Rigel.
        if (payload['drafts'] or any(row['status'] not in {'completed', 'failed', 'cancelled', 'reviewed'}
                                     or row['credential_ref'] is not None for row in payload['jobs'])):
            raise SwitchJobsError('fonte_ativa')
        with self._cursor(write=True) as cursor:
            for table in ('switch_update_jobs_runtime', *TABLES.values()):
                cursor.execute('SELECT count(*) FROM operacional.' + table)
                if cursor.fetchone() != (0,):
                    raise SwitchJobsError('conflito')
            references = tuple(row['username_ref'] for row in payload['jobs'] if row['username_ref'] is not None)
            if verify_references(references) is not True:
                raise SwitchJobsError('credenciais_pendentes')
            for group, table in TABLES.items():
                columns = COLUMNS[group]
                for row in payload[group]:
                    cursor.execute('INSERT INTO operacional.' + table + ' (' + ','.join(columns) + ') VALUES (' +
                                   ','.join('%s' for _ in columns) + ')', tuple(row[key] for key in columns))
            cursor.execute('INSERT INTO operacional.switch_update_jobs_runtime '
                           '(id,version,revisao,last_attempt_id,digest_inicial) VALUES (1,1,1,%s,%s)',
                           (payload['last_attempt_id'], public_digest(payload)))
            result = _read(cursor)
            if result.payload != payload or result.revision != 1 or verify_source() is not True:
                raise SwitchJobsError('conflito')
        return result
