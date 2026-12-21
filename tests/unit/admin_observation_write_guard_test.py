import unittest
from unittest.mock import MagicMock, patch

from services import admin_observation_write_guard as guard
from services.admin_baseline_write_guard import LOCK_KEY
from services.admin_observation_repository import AdminObservationError, AdminObservationRepository
from tests.unit.admin_observation_repository_test import Model, sample


class AdminObservationWriteGuardTest(unittest.TestCase):
    def test_lock_is_shared_with_baseline_and_legacy_writers(self):
        self.assertEqual(guard.LOCK_KEY, LOCK_KEY)
        cursor = MagicMock()
        cursor.fetchone.return_value = (True,)
        guard.lock_observation_writes(cursor)
        cursor.execute.assert_called_once_with('SELECT pg_try_advisory_xact_lock(%s,%s)', LOCK_KEY)

    def test_legacy_writer_allowed_only_before_authority_exists(self):
        for responses in ([(False,)], [(True,), (False,)]):
            cursor = MagicMock()
            cursor.fetchone.side_effect = responses
            guard.require_legacy_observation_writer(cursor)
        for responses in ([(True,), (True,)], [None], [(1,)], [(True,), None], [(True,), (0,)]):
            cursor = MagicMock()
            cursor.fetchone.side_effect = responses
            with self.assertRaises(AdminObservationError):
                guard.require_legacy_observation_writer(cursor)

    def test_busy_lock_blocks_initialization_and_update_before_modifying_rows(self):
        db = Model()
        repo = AdminObservationRepository(connection_factory=db.connection)
        db.lock_available = False
        with self.assertRaises(AdminObservationError):
            repo.initialize(sample())
        self.assertIsNone(db.row)
        db.lock_available = True
        repo.initialize(sample())
        db.lock_available = False
        with self.assertRaises(AdminObservationError):
            repo.save({'dispositivos': {}}, expected_revision=1)
        self.assertEqual(db.row, (1, 1, sample()))

    def test_legacy_bootstrap_and_shadow_are_blocked_by_sql_even_without_primary_flags(self):
        from pathlib import Path
        from scripts.database import import_admin_catalog as bootstrap
        from services import operational_admins as shadow
        from tests.unit.operational_admin_catalog_test import build
        from tests.unit.operational_admin_shadow_test import snapshot
        for writer, payload, error in ((bootstrap.write_admin_catalog, build(), bootstrap.ImportErrorSafe),
                                       (shadow.write_admin_snapshot, snapshot(Path('.')), shadow.SnapshotError)):
            connection, cursor = MagicMock(), MagicMock()
            connection.cursor.return_value.__enter__.return_value = cursor
            cursor.fetchone.side_effect = [('sentinel', 'sentinel_collector', 5433),
                                           (True,), (False,), (True,), (True,)]
            with patch('services.admin_observation_storage.enabled', return_value=False):
                with self.assertRaises(error):
                    writer(connection, payload)
            statements = [call.args[0] for call in cursor.execute.call_args_list]
            self.assertIn(guard.PRIMARY_SQL, statements)
            self.assertFalse(any(sql.startswith(('INSERT', 'UPDATE', 'DELETE', 'LOCK TABLE')) for sql in statements))


if __name__ == '__main__':
    unittest.main()
