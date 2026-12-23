"""Inactive SQL session for the existing Access Review persistence contract.

Only explicitly listed application queries are accepted. No backend selection,
SQLite access, process reconciliation or executor startup happens here.
"""

from collections.abc import Mapping
from contextlib import contextmanager
import re

from services import access_review_history_repository as repository


def key(query):
    return re.sub(r'\s+', ' ', query.strip()).casefold()


QUERIES = {}


def register(original, translated):
    QUERIES[key(original)] = translated


for original in (
    'SELECT operacional.purge_access_review_execution_configuration(?)',
    'SELECT payload FROM jobs WHERE id=?',
    'SELECT payload FROM jobs WHERE id IN (?,?)',
    "SELECT payload FROM jobs WHERE state='queued' ORDER BY created,rowid LIMIT 1",
    "SELECT count(*) FROM jobs WHERE state='queued'",
    "SELECT 1 FROM jobs WHERE state IN ('queued','running') LIMIT 1",
    "SELECT 1 FROM jobs WHERE state IN ('queued','running') AND id<>? LIMIT 1",
    "SELECT id,payload FROM jobs WHERE state='running'",
    "SELECT payload FROM jobs WHERE state='running'",
    "SELECT payload FROM jobs WHERE state IN ('queued','running') ORDER BY created LIMIT 1",
    'SELECT payload FROM jobs',
    'SELECT id,payload FROM jobs',
    'SELECT 1 FROM audit_execution WHERE execution_id = ?',
    'SELECT payload_json FROM audit_execution ORDER BY occurred_at DESC LIMIT ?',
    'SELECT execution_id,payload_json FROM audit_execution',
    'SELECT payload_json FROM audit_execution WHERE execution_id IN (?,?)',
    "DELETE FROM jobs WHERE id IN (?,?) AND state IN ('completed','failed')",
    'DELETE FROM audit_execution WHERE execution_id IN (?,?)',
):
    translated = original.replace('FROM jobs', 'FROM operacional.access_review_jobs').replace(
        'FROM audit_execution', 'FROM operacional.access_review_executions').replace('rowid', 'admission_order')
    register(original, translated.replace('?', '%s'))

JOB_INSERT = key('INSERT INTO jobs VALUES (?,?,?,?)')
JOB_UPSERT = key('INSERT INTO jobs VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET state=excluded.state,payload=excluded.payload')
JOB_UPDATE = key("UPDATE jobs SET state='failed',payload=? WHERE id=?")
JOB_PAYLOAD_UPDATE = key('UPDATE jobs SET payload=? WHERE id=?')
AUDIT_INSERT = key('INSERT INTO audit_execution VALUES (?, ?, ?, ?, ?)')


class Row(Mapping):
    def __init__(self, names, values):
        self.names, self.values = tuple(names), tuple(values)

    def __getitem__(self, item):
        return self.values[item] if isinstance(item, (int, slice)) else self.values[self.names.index(item)]

    def __iter__(self):
        # sqlite3.Row iteration yields values, used by JobStore and maintenance.
        return iter(self.values)

    def __len__(self):
        return len(self.values)

    def keys(self):
        return self.names

    def __repr__(self):
        return '<AccessReviewRow>'


class Result:
    def __init__(self, rows=(), rowcount=0):
        self.rows, self.rowcount = iter(rows), rowcount

    def fetchone(self):
        return next(self.rows, None)

    def fetchall(self):
        return list(self.rows)

    def __iter__(self):
        return self.rows


class AccessReviewSession:
    def __init__(self, *, connection_factory=None, identity_validator=None):
        self.factory = connection_factory or repository._connection
        self.validator = identity_validator
        self.connection = None
        self.started = self.closed = False

    def _begin(self):
        if self.closed:
            raise repository.AccessReviewHistoryError()
        if self.started:
            return
        self.connection = self.factory(read_only=False)
        if self.connection.autocommit:
            raise repository.AccessReviewHistoryError('dados_invalidos')
        with self.connection.cursor() as cursor:
            cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
            cursor.execute("SET LOCAL lock_timeout='2s'")
            cursor.execute("SET LOCAL statement_timeout='10s'")
            if self.validator is None:
                from services.operational_postgres import _identity
                _identity(cursor)
            else:
                self.validator(cursor)
            cursor.execute('SELECT pg_advisory_xact_lock(%s,%s)', repository.LOCK)
            cursor.execute(repository.MARKER)
            row = cursor.fetchone()
            if row is None:
                raise repository.AccessReviewHistoryError('nao_inicializado')
            if (len(row) != 3 or row[0] != 1 or type(row[1]) is not int or row[1] < 1
                    or type(row[2]) is not int or not 0 <= row[2] <= repository.MAX_INTEGER):
                raise repository.AccessReviewHistoryError('dados_invalidos')
        self.started = True

    def _job(self, cursor, parameters, *, upsert):
        if len(parameters) != 4:
            raise repository.AccessReviewHistoryError('dados_invalidos')
        identity, created, state, raw = parameters
        cursor.execute('SELECT admission_order,created FROM operacional.access_review_jobs WHERE id=%s', (identity,))
        previous = cursor.fetchone()
        if previous and not upsert:
            raise repository.AccessReviewHistoryError('conflito')
        if previous:
            order, original_created = previous
            if created != original_created:
                raise repository.AccessReviewHistoryError('dados_invalidos')
        else:
            cursor.execute('UPDATE operacional.access_review_history_runtime '
                           'SET last_admission_order=last_admission_order+1 '
                           'WHERE id=1 AND last_admission_order<%s RETURNING last_admission_order',
                           (repository.MAX_INTEGER,))
            allocated = cursor.fetchone()
            if not allocated:
                raise repository.AccessReviewHistoryError('limite_leitura')
            order = allocated[0]
        repository.validate({'version': 1, 'last_admission_order': order, 'executions': [],
            'jobs': [dict(id=identity, admission_order=order, created=created, state=state, payload=raw)]})
        if previous:
            cursor.execute('UPDATE operacional.access_review_jobs SET state=%s,payload=%s WHERE id=%s',
                           (state, raw, identity))
        else:
            cursor.execute('INSERT INTO operacional.access_review_jobs '
                           '(id,admission_order,created,state,payload) VALUES (%s,%s,%s,%s,%s)',
                           (identity, order, created, state, raw))

    def execute(self, query, parameters=()):
        try:
            normalized = key(query)
            if not isinstance(parameters, (tuple, list)):
                raise repository.AccessReviewHistoryError('dados_invalidos')
            if normalized == 'begin immediate':
                if self.started or parameters:
                    raise repository.AccessReviewHistoryError('conflito')
                self._begin()
                return Result()
            if normalized not in QUERIES and normalized not in (JOB_INSERT, JOB_UPSERT, JOB_UPDATE, JOB_PAYLOAD_UPDATE, AUDIT_INSERT):
                raise repository.AccessReviewHistoryError('dados_invalidos')
            if query.count('?') != len(parameters):
                raise repository.AccessReviewHistoryError('dados_invalidos')
            if normalized == key('SELECT payload_json FROM audit_execution ORDER BY occurred_at DESC LIMIT ?'):
                if type(parameters[0]) is not int or not 1 <= parameters[0] <= 500:
                    raise repository.AccessReviewHistoryError('dados_invalidos')
            self._begin()
            with self.connection.cursor() as cursor:
                if normalized in (JOB_INSERT, JOB_UPSERT):
                    self._job(cursor, parameters, upsert=normalized == JOB_UPSERT)
                elif normalized in (JOB_UPDATE, JOB_PAYLOAD_UPDATE):
                    raw, identity = parameters
                    cursor.execute('SELECT admission_order,created,state FROM operacional.access_review_jobs WHERE id=%s', (identity,))
                    previous = cursor.fetchone()
                    if previous:
                        state = 'failed' if normalized == JOB_UPDATE else previous[2]
                        self._job(cursor, (identity, previous[1], state, raw), upsert=True)
                    else:
                        return Result(rowcount=0)
                elif normalized == AUDIT_INSERT:
                    row = dict(zip(repository.COLUMNS['executions'], parameters))
                    repository.validate({'version': 1, 'last_admission_order': 0, 'jobs': [], 'executions': [row]})
                    cursor.execute('INSERT INTO operacional.access_review_executions '
                                   '(execution_id,occurred_at,status,payload_json,created_at) VALUES (%s,%s,%s,%s,%s)', parameters)
                else:
                    cursor.execute(QUERIES[normalized], parameters)
                count = cursor.rowcount
                names = [column.name for column in cursor.description] if cursor.description else []
                rows = cursor.fetchall() if names else []
                if len(rows) > repository.MAX_ROWS:
                    raise repository.AccessReviewHistoryError('limite_leitura')
                if not normalized.startswith('select') and count > 0:
                    cursor.execute('UPDATE operacional.access_review_history_runtime SET revisao=revisao+1 WHERE id=1')
                    if cursor.rowcount != 1:
                        raise repository.AccessReviewHistoryError('nao_inicializado')
                return Result([Row(names, values) for values in rows], count)
        except Exception as error:
            try:
                self.rollback()
            except Exception:
                pass
            if isinstance(error, repository.AccessReviewHistoryError):
                raise
            code = getattr(error, 'sqlstate', None)
            safe = repository.AccessReviewHistoryError('conflito' if code in
                ('23505', '23503', '55P03', '40001', '40P01') else 'indisponivel')
            safe.sqlstate = code if isinstance(code, str) and re.fullmatch('[0-9A-Z]{5}', code) else None
            raise safe from None

    def commit(self):
        if not self.started:
            return
        try:
            self.connection.commit()
        except Exception:
            try:
                self.rollback()
            except Exception:
                pass
            error = repository.AccessReviewHistoryError()
            error.commit_uncertain = True
            raise error from None
        finally:
            self.started = False
        self._release()

    def _release(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def rollback(self):
        try:
            if self.connection is not None:
                self.connection.rollback()
        finally:
            self.started = False
            self._release()

    def close(self):
        try:
            self.rollback()
        finally:
            self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, kind, error, traceback):
        if kind is None:
            self.commit()
        else:
            self.rollback()
        return False


def sql_job_store(root, *, connection_factory=None, identity_validator=None):
    """Explicit construction only, for isolated rehearsal. No default routing."""
    from services.access_review_v1.persistence import JobStore

    class SqlJobStore(JobStore):
        @contextmanager
        def connect(self):
            session = AccessReviewSession(connection_factory=connection_factory, identity_validator=identity_validator)
            try:
                with session:
                    yield session
            finally:
                session.close()

    return SqlJobStore(root)
