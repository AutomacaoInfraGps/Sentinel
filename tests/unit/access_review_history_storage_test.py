from contextlib import closing
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from scripts.database import rehearse_access_review_consumers as consumers
from services import access_review_history_storage as storage
from services.access_review_history_repository import AccessReviewHistoryError
from services.access_review_history_session import AccessReviewSession
from services.access_review_v1.persistence import JobStore
from tests.unit import access_review_history_session_test as session_tests


class AccessReviewHistoryStorageTest(unittest.TestCase):
    def setUp(self):
        fixture = session_tests.AccessReviewHistorySessionTest(methodName='runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.root, self.factory = fixture.root.resolve(), fixture.factory
        self.config = self.root / 'selection.json'
        self.required = self.root / 'required.json'
        for name, value in (('DATA_ROOT', self.root), ('CONFIG_PATH', self.config), ('REQUIRED_PATH', self.required)):
            context = patch.object(storage, name, value)
            context.start()
            self.addCleanup(context.stop)

    def selection(self):
        self.config.write_text('{"backend":"postgresql"}', encoding='utf-8')
        self.required.write_text('{"version":1}', encoding='utf-8')

    def session(self, root):
        self.assertEqual(Path(root), self.root)
        return AccessReviewSession(connection_factory=self.factory, identity_validator=lambda c: None)

    def test_absent_selection_preserves_sqlite_and_alternative_root_never_selects_sql(self):
        self.assertFalse(storage.enabled(self.root))
        self.selection()
        self.assertFalse(storage.enabled(self.root / 'homologacao'))

    def test_pair_exact_values_rigel_and_production_are_required(self):
        self.selection()
        with patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}):
            self.assertTrue(storage.enabled(self.root))
        for host, mode in (('DEV', 'production'), ('RIGEL', 'homologation')):
            with patch.dict('os.environ', {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                 self.assertRaises(AccessReviewHistoryError):
                storage.enabled(self.root)

    def test_partial_duplicate_boolean_oversized_and_invalid_config_fail_closed(self):
        for config, required in ((None, '{"version":1}'), ('{"backend":"postgresql"}', None),
            ('{"backend":"sqlite"}', '{"version":1}'), ('{"backend":"postgresql"}', '{"version":true}'),
            ('{"backend":"postgresql","backend":"postgresql"}', '{"version":1}'),
            (' ' * 4097, '{"version":1}')):
            self.config.unlink(missing_ok=True)
            self.required.unlink(missing_ok=True)
            if config is not None: self.config.write_text(config, encoding='utf-8')
            if required is not None: self.required.write_text(required, encoding='utf-8')
            with self.subTest(config=config[:60] if config else None), self.assertRaises(AccessReviewHistoryError):
                JobStore(self.root).get('unused')
            self.assertFalse((self.root / 'queue.sqlite3').exists())

    def test_selected_sql_failure_never_opens_or_creates_sqlite(self):
        self.selection()
        with patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
             patch.object(storage, 'connect', side_effect=AccessReviewHistoryError()), \
             patch('services.access_review_v1.persistence.sqlite3.connect') as sqlite:
            with self.assertRaises(AccessReviewHistoryError):
                JobStore(self.root).get('unused')
            sqlite.assert_not_called()

    def test_partial_selection_in_notifications_also_refuses_sqlite(self):
        from services.access_review_v1.notifications import _connect
        self.required.write_text('{"version":1}', encoding='utf-8')
        with patch('services.access_review_v1.notifications.sqlite3.connect') as sqlite:
            with self.assertRaises(AccessReviewHistoryError):
                _connect(self.root / 'executions.sqlite3')
            sqlite.assert_not_called()

    def test_actual_consumers_retention_and_original_manifest_layout_rules_use_sql(self):
        checks = consumers.exercise(self.root, self.factory, lambda cursor: None)
        self.assertTrue(all(checks.values()))
        with closing(sqlite3.connect(self.fixture.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM access_review_jobs').fetchone(), (3,))
            self.assertEqual(db.execute('SELECT count(*) FROM access_review_executions').fetchone(), (3,))

    def test_cleanup_refuses_stale_job_before_any_file_removal(self):
        identity = '00000000-0000-4000-8000-000000000099'
        value = {'id': identity, 'status': 'completed', 'created_at': 1.0, 'meta': {}}
        with patch.object(storage, 'enabled', return_value=True), patch.object(storage, 'connect', side_effect=self.session):
            store = JobStore(self.root)
            store.save(value)
            changed = dict(value, status='running')
            store.save(changed)
            touched = False
            with self.assertRaises(AccessReviewHistoryError):
                with storage.cleanup_transaction(self.root, identity, value, None):
                    touched = True
            self.assertFalse(touched)
            self.assertEqual(store.get(identity)['status'], 'running')

    def test_cleanup_rejects_explicit_monthly_attribution_even_if_caller_passes_it(self):
        identity = '00000000-0000-4000-8000-000000000098'
        value = {'id': identity, 'status': 'completed', 'created_at': 1.0,
                 'meta': {'attribution': {'trigger': 'monthly', 'requester': None}}}
        with patch.object(storage, 'enabled', return_value=True), patch.object(storage, 'connect', side_effect=self.session):
            store = JobStore(self.root)
            store.save(value)
            with self.assertRaises(AccessReviewHistoryError):
                with storage.cleanup_transaction(self.root, identity, value, None):
                    self.fail('Must not reach filesystem removal')
            self.assertIsNotNone(store.get(identity))

    def test_filesystem_failure_keeps_both_sql_records_and_allows_retry(self):
        from services.access_review_v1 import maintenance
        with patch.object(maintenance, '_remove_artifacts', side_effect=PermissionError('Synthetic permission denial')):
            with self.assertRaises(AccessReviewHistoryError):
                consumers.exercise(self.root, self.factory, lambda cursor: None)
        with closing(sqlite3.connect(self.fixture.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM access_review_jobs').fetchone(), (4,))
            self.assertEqual(db.execute('SELECT count(*) FROM access_review_executions').fetchone(), (4,))
        from datetime import datetime
        with patch.object(storage, 'enabled', return_value=True), patch.object(storage, 'connect', side_effect=self.session):
            result = maintenance.run(self.root, now=datetime.fromisoformat('2026-12-18T12:00:00+00:00').timestamp(), force=True)
        self.assertEqual(result['errors'], [])
        self.assertEqual(len(result['removed']), 1)


if __name__ == '__main__':
    unittest.main()
