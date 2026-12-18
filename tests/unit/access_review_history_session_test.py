"""Exercise unchanged JobStore/notification rules through the SQL session.

The local driver uses SQLite only as an SQL engine stand-in; advisory locking,
PG identity/roles and the real DDL require the separate native Rigel rehearsal.
"""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import types
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import rehearse_access_review_runtime as rehearsal
from services import access_review_history_repository as repository
from services.access_review_history_session import AccessReviewSession


class Busy(Exception):
    sqlstate = '55P03'


class Cursor:
    def __init__(self, connection):
        self.connection, self.result = connection, None
        self.description = None
        self.rowcount = -1

    def __enter__(self): return self
    def __exit__(self, *args): return False

    def execute(self, query, parameters=()):
        self.connection.calls.append((query, parameters))
        self.description = None
        self.rowcount = -1
        if query.startswith('SET '):
            return
        if query.startswith('SELECT pg_advisory'):
            if not self.connection.lock.acquire(timeout=0.05):
                raise Busy()
            self.connection.locked = True
            self.connection.db.execute('BEGIN IMMEDIATE')
            return
        sql = query.replace('operacional.', '').replace('%s', '?')
        self.result = self.connection.db.execute(sql, parameters)
        if self.result.description:
            self.description = [types.SimpleNamespace(name=row[0]) for row in self.result.description]
        self.rowcount = self.result.rowcount

    def fetchone(self): return self.result.fetchone()
    def fetchall(self): return self.result.fetchall()


class Connection:
    autocommit = False

    def __init__(self, path, lock):
        self.db, self.lock, self.locked = sqlite3.connect(path), lock, False
        self.calls = []

    def cursor(self): return Cursor(self)

    def release(self):
        if self.locked:
            self.locked = False
            self.lock.release()

    def commit(self):
        try: self.db.commit()
        finally: self.release()

    def rollback(self):
        try: self.db.rollback()
        finally: self.release()

    def close(self):
        self.release()
        self.db.close()


class AccessReviewHistorySessionTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / 'sql-driver.sqlite3'
        self.lock = threading.Lock()
        self.connections = []
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript('''
                CREATE TABLE access_review_history_runtime (
                    id INTEGER PRIMARY KEY, version INTEGER, revisao INTEGER, last_admission_order INTEGER);
                INSERT INTO access_review_history_runtime VALUES (1,1,1,0);
                CREATE TABLE access_review_jobs (id TEXT PRIMARY KEY,admission_order INTEGER UNIQUE,
                    created REAL,state TEXT,payload TEXT);
                CREATE TABLE access_review_executions (execution_id TEXT PRIMARY KEY,
                    occurred_at TEXT,status TEXT,payload_json TEXT,created_at TEXT);
            ''')

    def factory(self, *, read_only=False):
        connection = Connection(self.path, self.lock)
        self.connections.append(connection)
        return connection

    def session(self):
        return AccessReviewSession(connection_factory=self.factory, identity_validator=lambda cursor: None)

    def test_full_synthetic_queue_calendar_recovery_notification_and_deletion_flows(self):
        checks = rehearsal.exercise(self.root, self.factory, lambda cursor: None)
        self.assertTrue(all(checks.values()))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT last_admission_order FROM access_review_history_runtime').fetchone(), (4,))
            self.assertEqual(db.execute('SELECT count(*) FROM access_review_jobs').fetchone(), (2,))
            self.assertEqual(db.execute('SELECT count(*) FROM access_review_executions').fetchone(), (0,))
        self.assertFalse((self.root / 'queue.sqlite3').exists())
        self.assertFalse((self.root / 'executions.sqlite3').exists())

    def test_only_owned_queries_are_accepted_before_connection_and_no_identifiers_interpolated(self):
        for query in ('DROP TABLE jobs', 'SELECT * FROM jobs', 'SELECT payload FROM jobs; DELETE FROM jobs',
                      'SELECT payload FROM other', 'SELECT payload FROM jobs -- ignored'):
            with self.subTest(query=query), self.assertRaises(repository.AccessReviewHistoryError):
                self.session().execute(query)
        self.assertEqual(self.connections, [])
        session = self.session()
        try:
            value = "private'; DROP TABLE jobs;--"
            session.execute('SELECT payload FROM jobs WHERE id=?', (value,))
            statement, params = self.connections[-1].calls[-1]
            self.assertNotIn(value, statement)
            self.assertEqual(params, (value,))
        finally:
            session.close()

    def test_close_without_commit_rolls_back_and_capacity_counter_is_not_consumed(self):
        from tests.unit.access_review_history_repository_test import sample
        row = sample()['jobs'][0]
        session = self.session()
        session.execute('INSERT INTO jobs VALUES (?,?,?,?)',
                        (row['id'], row['created'], row['state'], row['payload']))
        session.close()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM access_review_jobs').fetchone(), (0,))
            self.assertEqual(db.execute('SELECT last_admission_order FROM access_review_history_runtime').fetchone(), (0,))

    def test_invalid_or_secret_payload_rolls_back_counter_and_any_prior_write(self):
        from tests.unit.access_review_history_repository_test import sample
        row = sample()['jobs'][0]
        session = self.session()
        try:
            session.execute('INSERT INTO jobs VALUES (?,?,?,?)',
                            (row['id'], row['created'], row['state'], row['payload']))
            with self.assertRaises(repository.AccessReviewHistoryError):
                session.execute('INSERT INTO jobs VALUES (?,?,?,?)', ('secret', 1.0, 'queued', '{"password":"PRIVATE"}'))
        finally:
            session.close()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM access_review_jobs').fetchone(), (0,))
            self.assertEqual(db.execute('SELECT last_admission_order FROM access_review_history_runtime').fetchone(), (0,))

    def test_upsert_preserves_created_order_and_rejects_mismatched_created(self):
        from tests.unit.access_review_history_repository_test import sample
        from services.access_review_history_session import JOB_UPSERT
        row = sample()['jobs'][0]
        with self.session() as session:
            session.execute(JOB_UPSERT, (row['id'], row['created'], row['state'], row['payload']))
            session.execute(JOB_UPSERT, (row['id'], row['created'], row['state'], row['payload'] + ' '))
        session.close()
        with self.session() as session:
            with self.assertRaises(repository.AccessReviewHistoryError):
                session.execute(JOB_UPSERT, (row['id'], 999.0, row['state'], row['payload']))
        session.close()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT admission_order,created,payload FROM access_review_jobs').fetchone(),
                             (1, row['created'], row['payload'] + ' '))
            self.assertEqual(db.execute('SELECT last_admission_order FROM access_review_history_runtime').fetchone(), (1,))

    def test_uninitialized_authority_never_creates_schema_or_falls_back(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('DELETE FROM access_review_history_runtime')
            db.commit()
        session = self.session()
        with self.assertRaises(repository.AccessReviewHistoryError) as caught:
            session.execute('SELECT payload FROM jobs')
        self.assertEqual(caught.exception.code, 'nao_inicializado')
        session.close()
        self.assertFalse((self.root / 'queue.sqlite3').exists())

    def test_commit_failure_is_uncertain_and_does_not_trigger_replay(self):
        connection = MagicMock(autocommit=False)
        connection.commit.side_effect = RuntimeError('PRIVATE details')
        session = self.session()
        session.connection, session.started = connection, True
        with self.assertRaises(repository.AccessReviewHistoryError) as caught:
            session.commit()
        self.assertTrue(caught.exception.commit_uncertain)
        self.assertNotIn('PRIVATE', str(caught.exception))
        connection.commit.assert_called_once()
        connection.rollback.assert_called_once()
        connection.close.assert_called_once()

    def test_identity_failure_releases_connection_and_does_not_expose_reason(self):
        connection = MagicMock(autocommit=False)
        session = AccessReviewSession(connection_factory=lambda **kwargs: connection,
            identity_validator=MagicMock(side_effect=RuntimeError('PRIVATE identity')))
        with self.assertRaises(repository.AccessReviewHistoryError) as caught:
            session.execute('SELECT payload FROM jobs')
        self.assertNotIn('PRIVATE', str(caught.exception))
        connection.rollback.assert_called_once()
        connection.close.assert_called_once()

    def test_commit_uncertainty_survives_rollback_failure_without_leaking_driver_text(self):
        connection = MagicMock(autocommit=False)
        connection.commit.side_effect = RuntimeError('PRIVATE commit')
        connection.rollback.side_effect = RuntimeError('PRIVATE rollback')
        session = self.session()
        session.connection, session.started = connection, True
        with self.assertRaises(repository.AccessReviewHistoryError) as caught:
            session.commit()
        self.assertTrue(caught.exception.commit_uncertain)
        self.assertNotIn('PRIVATE', str(caught.exception))
        connection.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
