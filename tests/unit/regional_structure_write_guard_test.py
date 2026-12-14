"""Synthetic fence tests; no PostgreSQL, files, vault or operational devices."""

from copy import deepcopy
import unittest
from unittest.mock import MagicMock, patch

from services import regional_structure_write_guard as guard
from services import operational_server_postgres as servers
from services import regional_structure_repository as repository
from scripts.database.import_server_catalog import write_catalog
from tests.unit.regional_structure_repository_test import sample
from tests.unit.regional_structure_atomic_projection_test import AtomicModel
from tests.unit.operational_server_shadow_test import Cursor, connection


class FenceCursor(Cursor):
    def __init__(self, *, table=True, primary=True, isolation='read committed', after_lock=None):
        super().__init__()
        self.table, self.primary, self.isolation = table, primary, isolation
        self.after_lock = after_lock

    def execute(self, sql, params=None):
        if self.failure and self.failure in sql:
            self.calls.append((sql, params))
            raise RuntimeError('PRIVATE DRIVER DETAIL')
        super().execute(sql, params)
        if sql == guard.ISOLATION_SQL:
            self.result = (self.isolation,)
        elif sql == guard.LOCK_SQL and self.after_lock:
            self.after_lock(self)
        elif sql == guard.TABLE_SQL:
            self.result = (self.table,)
        elif sql == guard.PRIMARY_SQL:
            self.result = (self.primary,)


class RegionalStructureWriteGuardTest(unittest.TestCase):
    def test_no_table_or_uninitialized_table_keeps_legacy_authorized(self):
        for table, primary in ((False, False), (True, False)):
            cursor = FenceCursor(table=table, primary=primary)
            guard.require_legacy_server_writer(cursor)
            statements = [sql for sql, _ in cursor.calls]
            self.assertEqual(statements[:3], [guard.ISOLATION_SQL, guard.LOCK_SQL, guard.TABLE_SQL])
            self.assertEqual(guard.PRIMARY_SQL in statements, table)
            self.assertFalse(any(sql.startswith(('INSERT', 'UPDATE', 'DELETE', 'LOCK TABLE'))
                                 for sql in statements))

    def test_primary_marker_blocks_even_without_any_local_config(self):
        with patch('pathlib.Path.read_text', side_effect=AssertionError('No local config')):
            with self.assertRaises(guard.RegionalWriteBlocked) as error:
                guard.require_legacy_server_writer(FenceCursor())
        self.assertNotIn('PRIVATE', str(error.exception))

    def test_check_happens_after_serialization_not_before_waiting(self):
        def initialization_committed(cursor):
            cursor.table, cursor.primary = True, True

        cursor = FenceCursor(table=False, primary=False, after_lock=initialization_committed)
        with self.assertRaises(guard.RegionalWriteBlocked):
            guard.require_legacy_server_writer(cursor)
        statements = [sql for sql, _ in cursor.calls]
        self.assertLess(statements.index(guard.LOCK_SQL), statements.index(guard.TABLE_SQL))

    def test_snapshot_isolation_cannot_reuse_pre_activation_view(self):
        for isolation in ('repeatable read', 'serializable', 'unknown', None):
            cursor = FenceCursor(isolation=isolation)
            with self.subTest(isolation=isolation), self.assertRaises(guard.RegionalWriteBlocked):
                guard.require_legacy_server_writer(cursor)
            self.assertEqual([sql for sql, _ in cursor.calls], [guard.ISOLATION_SQL])

    def test_ambiguous_sql_results_fail_closed(self):
        for value in (None, 0, 1, 'false'):
            for field in ('table', 'primary'):
                cursor = FenceCursor(**{field: value})
                with self.subTest(value=value, field=field), self.assertRaises(guard.RegionalWriteBlocked):
                    guard.require_legacy_server_writer(cursor)

    def test_lock_or_authority_query_failure_never_authorizes(self):
        for statement in (guard.LOCK_SQL, guard.TABLE_SQL, guard.PRIMARY_SQL):
            cursor = FenceCursor()
            cursor.failure = statement
            with self.subTest(statement=statement), self.assertRaises(RuntimeError):
                guard.require_legacy_server_writer(cursor)
            self.assertFalse(any(sql.startswith(('INSERT', 'UPDATE', 'LOCK TABLE'))
                                 for sql, _ in cursor.calls))

    def test_real_shadow_and_seed_writers_stop_before_table_locks_or_mutations(self):
        snapshot = servers.prepare_server_snapshot(sample())
        for writer in (lambda conn: servers.write_server_snapshot(conn, snapshot),
                       lambda conn: write_catalog(conn, MagicMock())):
            cursor = FenceCursor()
            with self.subTest(writer=writer), self.assertRaises(guard.RegionalWriteBlocked):
                writer(connection(cursor))
            self.assertFalse(any(sql.startswith(('LOCK TABLE', 'INSERT', 'UPDATE'))
                                 for sql, _ in cursor.calls))

    def test_primary_transaction_locks_before_aggregate_and_rolls_back_on_lock_error(self):
        db = AtomicModel()
        repo = repository.RegionalStructureRepository(connection_factory=db.connection)
        with patch('services.operational_postgres._identity'):
            repo.initialize(sample())
            statements = db.calls
            lock = statements.index(guard.LOCK_SQL)
            aggregate = next(i for i, sql in enumerate(statements) if sql.startswith('INSERT INTO operacional.estrutura'))
            projection = next(i for i, sql in enumerate(statements) if sql.startswith('LOCK TABLE'))
            self.assertLess(lock, aggregate)
            self.assertLess(aggregate, projection)
            before = deepcopy(db.state)
            db.fail = guard.LOCK_SQL
            with self.assertRaises(repository.RegionalStructureError):
                repo.save(sample(), expected_revision=1)
            self.assertEqual(db.state, before)
            self.assertEqual(db.rollbacks, 1)

    def test_sql_mode_does_not_enqueue_legacy_snapshots(self):
        with patch.object(servers, 'shadow_enabled', return_value=True), \
                patch('services.regional_structure_storage.enabled', return_value=True), \
                patch.object(servers, '_worker') as worker, \
                patch.object(servers, 'prepare_server_snapshot') as prepare:
            self.assertFalse(servers.enqueue_server_snapshot({}, servers.PROJECT_ROOT / 'estrutura_regionais.json', MagicMock()))
        worker.submit.assert_not_called()
        prepare.assert_not_called()

    def test_worker_rechecks_selection_when_consuming_already_queued_snapshot(self):
        for selected in (True, repository.RegionalStructureError()):
            worker = servers.ServerShadowWorker()
            worker.pending = MagicMock()
            worker.pending.get.side_effect = [(MagicMock(), MagicMock()), SystemExit()]
            kwargs = ({'side_effect': selected} if isinstance(selected, Exception)
                      else {'return_value': selected})
            with patch.object(servers, 'shadow_enabled', return_value=True), \
                    patch('services.regional_structure_storage.enabled', **kwargs), \
                    patch.object(servers, 'connect_collector') as connect:
                with self.assertRaises(SystemExit):
                    worker._run()
            connect.assert_not_called()
            worker.pending.task_done.assert_called_once()


if __name__ == '__main__':
    unittest.main()
