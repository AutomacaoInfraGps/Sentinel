from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from flask import Flask, jsonify
from services import switch_firmware_inventory_storage as storage, switch_firmware_reader
from services.switch_firmware_inventory_repository import FirmwareInventoryRepository, FirmwareInventoryError
from services.switch_update_v01.scheduler import SchedulerSettings, SwitchUpdateScheduler, ScheduleError
from tests.unit.switch_firmware_inventory_repository_test import Model, sample
from tests.unit.vpn_manager_only_test import load_function

ROOT = Path(__file__).resolve().parents[2]


class FirmwareInventoryStorageTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.enterContext(patch.object(storage, 'CONFIG_PATH', self.root / 'config.json'))
        self.enterContext(patch.object(storage, 'REQUIRED_PATH', self.root / 'required.json'))
        self.enterContext(patch.dict('os.environ', COMPUTERNAME='RIGEL', SENTINEL_RUNTIME_MODE='production'))
        self.db = Model()
        self.repo = FirmwareInventoryRepository(connection_factory=self.db.connection)
        self.repo.initialize(sample(), verify_source=lambda: True)
        self.enterContext(patch.object(storage, 'FirmwareInventoryRepository', return_value=self.repo))
        self.scheduler = SwitchUpdateScheduler(
            SchedulerSettings(database_path=self.root / 'jobs.sqlite3', firmware_dir=self.root / 'firmware'),
            protector=Mock(), now=lambda: datetime(2026, 12, 16, 12, tzinfo=timezone.utc))

    def enable(self):
        storage.CONFIG_PATH.write_text('{"backend":"postgresql"}')
        storage.REQUIRED_PATH.write_text('{"version":1}')

    def test_absent_flags_keep_sqlite_and_complete_flags_select_sql_without_copying_old_values(self):
        self.assertFalse(storage.enabled())
        self.scheduler.record_firmware_identity(host='192.0.2.1', current_version='SQLITE_OLD')
        self.assertEqual(self.scheduler.get_firmware_identity('192.0.2.1')['current_version'], 'SQLITE_OLD')
        self.enable()
        with patch.object(self.scheduler, '_connect', side_effect=AssertionError('No SQLite inventory')):
            self.assertEqual(self.scheduler.get_firmware_identity('192.0.2.1')['current_version'], 'v1')
            self.assertEqual(len(self.scheduler.list_firmware_inventory()), 1)
            result = self.scheduler.record_firmware_identity(host=' 192.0.2.1 ', current_version=' v2 ', model='X')
            self.assertEqual(result['current_version'], 'v2')
            self.assertEqual(result['model'], 'LONG MODEL')
            self.assertIn('checked_at_brasilia', result)
            self.assertEqual(self.repo.read().revision, 2)
        with closing(self.scheduler._connect()) as connection:
            self.assertEqual(connection.execute('SELECT current_version FROM switch_firmware_inventory').fetchone()[0], 'SQLITE_OLD')

    def test_job_tables_still_use_sqlite_and_are_unchanged_by_primary_inventory(self):
        with closing(self.scheduler._connect()) as connection:
            tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            before = {table: [tuple(row) for row in connection.execute('SELECT * FROM "' + table + '"')]
                      for table in tables if table != 'switch_firmware_inventory'}
        self.enable()
        self.scheduler.record_firmware_identity(host='192.0.2.1', current_version='v2')
        self.scheduler.list_firmware_inventory()
        self.assertEqual(self.scheduler.list_schedules(), [])
        with closing(self.scheduler._connect()) as connection:
            after = {table: [tuple(row) for row in connection.execute('SELECT * FROM "' + table + '"')]
                     for table in before}
        self.assertEqual(before, after)

    def test_primary_errors_or_missing_host_never_fall_back_to_sqlite(self):
        self.enable()
        with patch.object(self.scheduler, '_connect', side_effect=AssertionError('No fallback')):
            with self.assertRaises(ScheduleError):
                self.scheduler.get_firmware_identity('missing')
            with patch.object(self.repo, 'read', side_effect=FirmwareInventoryError('conflito')):
                with self.assertRaises(FirmwareInventoryError):
                    self.scheduler.list_firmware_inventory()
            self.db.commit_failure = True
            with self.assertRaises(FirmwareInventoryError):
                self.scheduler.record_firmware_identity(host='192.0.2.1', current_version='v2')
        self.assertEqual(self.db.row[1], 1)

    def test_partial_duplicate_or_boolean_flags_and_wrong_machine_are_rejected(self):
        storage.CONFIG_PATH.write_text('{"backend":"postgresql"}')
        with self.assertRaises(FirmwareInventoryError):
            storage.enabled()
        for value in ('{"version":true}', '{"version":1,"version":1}', '{}'):
            storage.REQUIRED_PATH.write_text(value)
            with self.assertRaises(FirmwareInventoryError):
                storage.enabled()
        self.enable()
        with patch.dict('os.environ', COMPUTERNAME='OTHER'):
            with self.assertRaises(FirmwareInventoryError):
                storage.enabled()

    def test_ui_helpers_share_native_snapshot_and_cannot_use_old_mirror_over_primary(self):
        self.enable()
        with patch.object(self.repo, 'read', wraps=self.repo.read) as read:
            with Flask(__name__).test_request_context():
                records = self.scheduler.list_firmware_inventory()
                helper = load_function('_switch_firmware_inventory_leitura_sql', {})
                with patch.object(switch_firmware_reader, 'fetch_snapshot', side_effect=AssertionError('No mirror')):
                    self.assertEqual(helper(records, audit_surface='switches'), records)
                    records[0]['model'] = 'STALE_MODEL'
                    with self.assertRaises(FirmwareInventoryError):
                        helper(records, audit_surface='switches')
            read.assert_called_once()
        app = Flask(__name__)
        app.register_error_handler(FirmwareInventoryError,
            load_function('firmware_inventory_unavailable', {'jsonify': jsonify}))
        app.add_url_rule('/inventory', view_func=lambda: (_ for _ in ()).throw(FirmwareInventoryError('conflito')))
        response = app.test_client().get('/inventory')
        self.assertEqual(response.status_code, 409)
        self.assertFalse(response.get_json()['success'])

    def test_optional_mirror_workers_are_not_started_in_primary_mode(self):
        self.enable()
        from services import operational_switch_firmware
        self.assertFalse(operational_switch_firmware.automatic_enabled())
        self.assertIsNone(operational_switch_firmware.start_firmware_sync_worker())
        self.assertIsNone(switch_firmware_reader.start_reader())

    def test_both_legacy_sql_writers_are_blocked_before_any_mirror_write(self):
        from scripts.database import import_switch_firmware_catalog, sync_switch_firmware_catalog
        from services.switch_firmware_inventory_write_guard import FirmwareInventoryWriteBlocked, LOCK_SQL
        for module in (import_switch_firmware_catalog, sync_switch_firmware_catalog):
            connection, cursor = Mock(), Mock()
            connection.cursor.return_value = cursor
            cursor.__enter__ = Mock(return_value=cursor)
            cursor.__exit__ = Mock(return_value=False)
            cursor.fetchone.side_effect = [('read committed',), (True,), (True,)]
            with patch.object(module, '_identity'), self.assertRaises(FirmwareInventoryWriteBlocked):
                module.write_catalog(connection, Mock())
            statements = [call.args[0] for call in cursor.execute.call_args_list]
            self.assertIn(LOCK_SQL, statements)
            self.assertFalse(any(sql.startswith(('INSERT ', 'UPDATE ', 'LOCK TABLE ')) for sql in statements))


if __name__ == '__main__':
    unittest.main()
