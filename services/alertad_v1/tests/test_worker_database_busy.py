"""SQLite contention tests with synthetic data; no Windows, AD or notifier calls."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from alertad.persistence import EventStore
from alertad.rules import GroupMatcher
from alertad.worker import AlertWorker, _is_transient_database_error
from tests.test_worker import FakeResolver, FakeSource, xml_event
from tests.test_authentication import SID, xml as authentication_xml


class DatabaseBusyTests(unittest.TestCase):
    def make_worker(self, folder, source=None, output=None):
        store = EventStore(Path(folder) / 'test.db', database_mode='dry_run')
        original_connect = store._connect

        def quick_connection():
            connection = original_connect()
            connection.execute('PRAGMA busy_timeout=20')
            return connection

        store._connect = quick_connection
        worker = AlertWorker(
            source=source or FakeSource([xml_event(1), xml_event(2)]),
            store=store, resolver=FakeResolver(), matcher=GroupMatcher(),
            channels=('teams',), batch_size=1, poll_interval_seconds=0.01,
            dry_run=True, clock=lambda: datetime(2026, 12, 2, tzinfo=timezone.utc),
            on_dry_run_message=output,
        )
        return worker, store

    def start_worker(self, worker, stop):
        errors = []

        def run():
            try:
                worker.run(stop)
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=run)
        thread.start()
        return thread, errors

    def test_reader_blocks_commit_then_resume_preserves_checkpoint_and_events(self):
        with tempfile.TemporaryDirectory() as folder:
            stop = threading.Event()
            output = []

            def completed(message):
                output.append(message)
                if len(output) == 2:
                    stop.set()

            worker, store = self.make_worker(folder, output=completed)
            blocked = threading.Event()
            with closing(sqlite3.connect(store.database_path, check_same_thread=False)) as reader:
                original_add = store.add_event
                reader_started = False

                def add(*args, **kwargs):
                    nonlocal reader_started
                    if kwargs['checkpoint_advance'].next.sequence == 2 and not reader_started:
                        reader.execute('BEGIN')
                        reader.execute('SELECT COUNT(*) FROM events').fetchone()
                        reader_started = True
                    return original_add(*args, **kwargs)

                original_record = worker._record_database_busy

                def record(exc, *, phase):
                    original_record(exc, phase=phase)
                    blocked.set()

                with patch.object(store, 'add_event', side_effect=add), patch.object(
                    worker, '_record_database_busy', side_effect=record
                ):
                    thread, errors = self.start_worker(worker, stop)
                    try:
                        self.assertTrue(blocked.wait(3))
                        self.assertTrue(thread.is_alive())
                        self.assertEqual(reader.execute('SELECT COUNT(*) FROM events').fetchone()[0], 1)
                        self.assertEqual(reader.execute('SELECT sequence FROM collection_checkpoints').fetchone()[0], 1)
                        reader.rollback()
                        thread.join(3)
                    finally:
                        reader.rollback()
                        stop.set()
                        thread.join(3)
                self.assertFalse(thread.is_alive())
                self.assertEqual(errors, [])
                self.assertEqual(store.event_count(), 2)
                self.assertEqual(store.get_checkpoint(worker.source.source).sequence, 2)
                self.assertEqual(worker.metrics.events_persisted, 2)
                self.assertEqual(len(output), 2)
                self.assertEqual(store.pending_deliveries(), [])

    def test_prolonged_writer_lock_retries_and_allows_shutdown(self):
        with tempfile.TemporaryDirectory() as folder:
            worker, store = self.make_worker(folder)
            stop = threading.Event()
            retries = threading.Event()
            original_record = worker._record_database_busy

            def record(exc, *, phase):
                original_record(exc, phase=phase)
                if worker.metrics.database_busy_retries >= 3:
                    retries.set()

            # Acquire after startup claim recovery, before the first event write.
            original_read = worker.source.read_new_events
            with closing(sqlite3.connect(store.database_path, check_same_thread=False)) as blocker:
                acquired = False

                def read(*args, **kwargs):
                    nonlocal acquired
                    if not acquired:
                        blocker.execute('BEGIN IMMEDIATE')
                        acquired = True
                    return original_read(*args, **kwargs)

                with patch.object(worker.source, 'read_new_events', side_effect=read), patch.object(
                    worker, '_record_database_busy', side_effect=record
                ):
                    thread, errors = self.start_worker(worker, stop)
                    try:
                        self.assertTrue(retries.wait(3))
                        self.assertTrue(thread.is_alive())
                        self.assertIsNone(store.get_checkpoint(worker.source.source))
                        stop.set()
                        thread.join(3)
                    finally:
                        blocker.rollback()
                        stop.set()
                        thread.join(3)
                self.assertEqual(errors, [])
                self.assertFalse(thread.is_alive())
                self.assertEqual(store.event_count(), 0)

    def test_authentication_commit_retry_does_not_duplicate_alerts(self):
        with tempfile.TemporaryDirectory() as folder:
            source = FakeSource([authentication_xml(record=i) for i in range(1, 4)])
            worker, store = self.make_worker(folder, source=source)
            store.sync_monitored_accounts([dict(SID=SID, SamAccountName='svc.test', Enabled=True)])

            class Scope:
                accounts = {SID: {'SamAccountName': 'svc.test'}}
                def refresh_scope(self):
                    pass
                def resolve_account(self, event):
                    return SID
                def check_due(self, clock):
                    return 0

            worker.lockouts = Scope()
            stop = threading.Event()
            blocked = threading.Event()
            original_add = store.add_authentication_event
            original_record = worker._record_database_busy

            with closing(sqlite3.connect(store.database_path, check_same_thread=False)) as reader:
                acquired = False

                def add(event, **kwargs):
                    nonlocal acquired
                    if event.event_record_id == 2 and not acquired:
                        reader.execute('BEGIN')
                        reader.execute('SELECT COUNT(*) FROM authentication_events').fetchone()
                        acquired = True
                    result = original_add(event, **kwargs)
                    if event.event_record_id == 3:
                        stop.set()
                    return result

                def record(exc, *, phase):
                    original_record(exc, phase=phase)
                    blocked.set()

                with patch.object(store, 'add_authentication_event', side_effect=add), patch.object(
                    worker, '_record_database_busy', side_effect=record
                ):
                    thread, errors = self.start_worker(worker, stop)
                    try:
                        self.assertTrue(blocked.wait(3))
                        self.assertEqual(reader.execute('SELECT COUNT(*) FROM authentication_events').fetchone()[0], 1)
                        self.assertEqual(reader.execute('SELECT COUNT(*) FROM account_alerts').fetchone()[0], 0)
                        self.assertEqual(reader.execute('SELECT sequence FROM collection_checkpoints').fetchone()[0], 1)
                        reader.rollback()
                        thread.join(3)
                    finally:
                        reader.rollback()
                        stop.set()
                        thread.join(3)
                self.assertFalse(thread.is_alive())
                self.assertEqual(errors, [])
            with closing(sqlite3.connect(store.database_path)) as connection:
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM authentication_events').fetchone()[0], 3)
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM account_alerts').fetchone()[0], 2)
                counts = connection.execute('SELECT COUNT(*) FROM account_alerts GROUP BY kind').fetchall()
                self.assertTrue(all(row[0] == 1 for row in counts))
            self.assertEqual(store.get_checkpoint(source.source).sequence, 3)
            self.assertEqual(worker.metrics.events_persisted, 3)
            self.assertEqual(store.pending_deliveries(), [])

    def test_non_busy_database_error_is_not_suppressed(self):
        with tempfile.TemporaryDirectory() as folder:
            worker, _ = self.make_worker(folder)
            failure = sqlite3.OperationalError('attempt to write a readonly database')
            with patch.object(worker, 'ingest_available', side_effect=failure):
                with self.assertRaises(sqlite3.OperationalError) as caught:
                    worker.run(threading.Event())
            self.assertIs(caught.exception, failure)

    def test_maintenance_busy_is_retried_without_reingesting_committed_events(self):
        with tempfile.TemporaryDirectory() as folder:
            worker, store = self.make_worker(folder, source=FakeSource([xml_event(1)]))
            stop = threading.Event()
            calls = 0

            def maintenance():
                nonlocal calls
                calls += 1
                if calls == 1:
                    raise sqlite3.OperationalError('database is locked')
                stop.set()
                return 0

            with patch.object(worker, 'run_maintenance', side_effect=maintenance):
                worker.run(stop)
            self.assertEqual(calls, 2)
            self.assertEqual(store.event_count(), 1)
            self.assertEqual(worker.metrics.events_persisted, 1)
            self.assertEqual(worker.metrics.events_duplicate, 0)
            self.assertEqual(worker.metrics.database_busy_retries, 1)

    def test_retry_logging_omits_exception_text(self):
        with tempfile.TemporaryDirectory() as folder:
            worker, _ = self.make_worker(folder)
            error = sqlite3.OperationalError('PRIVATE_EXCEPTION_TEXT')
            error.sqlite_errorcode = sqlite3.SQLITE_BUSY
            with self.assertLogs('alertad.worker', level='WARNING') as logs:
                worker._record_database_busy(error, phase='ingestion')
            self.assertIn('database_busy', logs.output[0])
            self.assertNotIn('PRIVATE_EXCEPTION_TEXT', logs.output[0])

    def test_non_busy_maintenance_error_is_not_suppressed(self):
        with tempfile.TemporaryDirectory() as folder:
            worker, _ = self.make_worker(folder, source=FakeSource([]))
            failure = sqlite3.OperationalError('disk I/O error')
            with patch.object(worker, 'run_maintenance', side_effect=failure):
                with self.assertRaises(sqlite3.OperationalError) as caught:
                    worker.run(threading.Event())
            self.assertIs(caught.exception, failure)

    def test_single_run_still_reports_busy_to_caller(self):
        with tempfile.TemporaryDirectory() as folder:
            worker, _ = self.make_worker(folder)
            failure = sqlite3.OperationalError('database is locked')
            with patch.object(worker, 'ingest_available', side_effect=failure):
                with self.assertRaises(sqlite3.OperationalError):
                    worker.run_once()

    def test_classification_uses_primary_sqlite_code(self):
        for code in (5, 6, 5 | (2 << 8), 6 | (1 << 8)):
            error = sqlite3.OperationalError('opaque')
            error.sqlite_errorcode = code
            self.assertTrue(_is_transient_database_error(error))
        for message in ('database is locked', 'database table is locked'):
            self.assertTrue(_is_transient_database_error(sqlite3.OperationalError(message)))
        for message in ('attempt to write a readonly database', 'disk I/O error', 'no such table: events'):
            self.assertFalse(_is_transient_database_error(sqlite3.OperationalError(message)))
        error = sqlite3.OperationalError('database is locked')
        error.sqlite_errorcode = sqlite3.SQLITE_READONLY
        self.assertFalse(_is_transient_database_error(error))


if __name__ == '__main__':
    unittest.main()
