from pathlib import Path
import unittest
from unittest.mock import patch

from services import alertad_v2_capture_sql as core
from services.alertad_v2_directory_sql import PostgresDirectoryTasks, PostgresCommandMailbox
from services.alertad_v2.src.alertad_v2 import directory_tasks as rules
from scripts.database import rehearse_alertad_v2_directory as proof
from tests.unit import alertad_v2_capture_core_test as fixtures
from tools.manual import build_alertad_v2_directory_queries as build

DATABASE = 'sentinel_alertad_v2_directory_20261229_120000_001'


class DirectorySQLTests(unittest.TestCase):
    def setUp(self):
        fixtures.CaptureCoreTests.setUp(self)
        self.factory = lambda: fixtures.Connection(self.dest, database=DATABASE)
        core.PostgresCaptureJournal(DATABASE, self.factory).initialize_synthetic()

    def stores(self):
        tasks, mailbox = PostgresDirectoryTasks(DATABASE, self.factory), PostgresCommandMailbox(DATABASE, self.factory)
        tasks.initialize_synthetic()
        mailbox.initialize_synthetic()
        self.addCleanup(tasks.close)
        self.addCleanup(mailbox.close)
        return tasks, mailbox

    def test_all_eleven_tables_match_original_rules_through_explicit_transport_double(self):
        result = proof.exercise(DATABASE, self.factory, check_contention=False)
        self.assertTrue(result['onze_tabelas_conferem_com_referencia_sqlite'])
        self.assertFalse(result['disputa_e_snapshot_postgresql_conferidos'])

    def test_catalog_matches_sdk_and_cross_store_mailbox_statements_are_directory_only(self):
        self.assertEqual(build.generated(), build.OUTPUT.read_text(encoding='utf-8'))
        catalogs = build.queries()
        self.assertEqual(len(catalogs['directory']), 33)
        self.assertEqual(len(catalogs['commands']), 12)
        self.assertIn('SELECT status,COUNT(*) FROM jobs WHERE request_id=? GROUP BY status', catalogs['directory'])
        self.assertNotIn('SELECT status,COUNT(*) FROM jobs WHERE request_id=? GROUP BY status', catalogs['commands'])

    def test_initialization_refuses_reload_and_unknown_sql_before_mutation(self):
        tasks, mailbox = self.stores()
        for store in (tasks, mailbox):
            with self.assertRaises(core.CaptureSQLError):
                store.initialize_synthetic()
            before = proof.sql_rows(store, controls=True)
            with self.assertRaises(core.CaptureSQLError):
                with store._transaction():
                    store._connection.execute('DELETE FROM jobs')
            self.assertEqual(proof.sql_rows(store, controls=True), before)
        for database in ('sentinel', 'sentinel_alertad_v2_effects_20261229_120000_001'):
            with self.assertRaises(core.CaptureSQLError):
                PostgresDirectoryTasks(database, self.factory)

    def test_scope_change_during_lockout_query_does_not_overwrite_new_revision(self):
        tasks, mailbox = self.stores()
        tasks.sync_accounts(['synthetic'])
        tasks.record_lockout('synthetic', 'old', at=proof.NOW, locked=True)
        now = proof.NOW + proof.timedelta(minutes=65)
        tasks.run_due(proof.Reader(lock=False, callback=lambda:
            PostgresDirectoryTasks(DATABASE, self.factory).record_lockout('synthetic', 'new', at=now, locked=True)), now=now)
        self.assertEqual(tasks.lockout_view('synthetic')['revision'], 'new')
        self.assertEqual(tasks.lockout_view('synthetic')['locked'], 1)
        self.assertFalse(tasks.notices())

    def test_mailbox_refuses_wrong_scope_and_identity_conflict_without_partial_state(self):
        tasks, mailbox = self.stores()
        mailbox.touch(['one', 'two'], now=proof.NOW)
        self.assertEqual(mailbox.request(['one'], now=proof.NOW)['status'], 'unavailable')
        mailbox.request(['one', 'two'], now=proof.NOW, request_id='a'*32)
        mailbox.touch(['one'], now=proof.NOW)
        before = proof.sql_rows(mailbox, controls=True)
        with self.assertRaises(ValueError):
            mailbox.request(['one'], now=proof.NOW, request_id='a'*32)
        self.assertEqual(proof.sql_rows(mailbox, controls=True), before)

    def test_manual_queue_capacity_and_heartbeat_rollback_are_preserved(self):
        tasks, mailbox = self.stores()
        mailbox.touch(['synthetic'], now=proof.NOW)
        with mailbox._transaction():
            for number in range(128):
                mailbox._connection.execute('INSERT INTO commands VALUES(?,?,?,?,?,?,0,0)',
                    (f'{number:032x}', 'synthetic-digest', '["synthetic"]', 'pending',
                     (proof.NOW-proof.timedelta(minutes=16)).isoformat(), proof.NOW.isoformat()))
        before = proof.sql_rows(mailbox, controls=True)
        with self.assertRaises(RuntimeError):
            mailbox.request(['synthetic'], now=proof.NOW, request_id='f'*32)
        self.assertEqual(proof.sql_rows(mailbox, controls=True), before)
        with patch.object(mailbox, '_commit', side_effect=RuntimeError('synthetic')):
            with self.assertRaises(core.CaptureSQLError):
                mailbox.touch(['different'], now=proof.NOW)
        self.assertEqual(proof.sql_rows(mailbox, controls=True), before)

    def test_wrong_reader_type_records_failure_and_does_not_emit_notice(self):
        tasks, mailbox = self.stores()
        tasks.sync_accounts(['synthetic'])
        tasks.plan_day(now=proof.NOW)
        with self.assertRaises(ValueError):
            tasks.run_due(proof.Reader(password=object()), now=proof.NOW)
        self.assertEqual(tasks.password_view('synthetic', now=proof.NOW)['status'], 'unavailable')
        self.assertEqual(proof.sql_rows(tasks)['query_audit'][0][-1], 'unavailable')
        self.assertFalse(tasks.notices())


if __name__ == '__main__':
    unittest.main()
