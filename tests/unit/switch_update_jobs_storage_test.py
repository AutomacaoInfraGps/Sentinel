import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from services import switch_update_jobs_storage as storage
from services.switch_update_jobs_repository import SwitchJobsError
from services.switch_update_v01.scheduler import SwitchUpdateScheduler, SchedulerSettings
from tests.unit.switch_update_scheduler_test import XorProtector


class SwitchJobsStorageTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.config = self.directory / 'config.json'
        self.guard = self.directory / 'guard.json'
        for target, value in (('CONFIG_PATH', self.config), ('REQUIRED_PATH', self.guard)):
            p = patch.object(storage, target, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.dict(os.environ, COMPUTERNAME='RIGEL', SENTINEL_RUNTIME_MODE='production')
        p.start()
        self.addCleanup(p.stop)

    def write(self):
        self.config.write_text('{"backend":"postgresql"}')
        self.guard.write_text('{"version":1}')

    def test_absent_flags_preserve_current_backend(self):
        self.assertFalse(storage.enabled())

    def test_partial_or_invalid_configuration_never_falls_back(self):
        for config, guard in ((None, '{"version":1}'), ('{"backend":"postgresql"}', None),
                              ('{}', '{"version":1}'), ('{"backend":"postgresql"}', '{"version":true}'),
                              ('{"backend":"postgresql","backend":"postgresql"}', '{"version":1}')):
            self.config.unlink(missing_ok=True)
            self.guard.unlink(missing_ok=True)
            if config is not None:
                self.config.write_text(config)
            if guard is not None:
                self.guard.write_text(guard)
            with self.subTest(config=config, guard=guard), self.assertRaises(SwitchJobsError):
                storage.enabled()

    def test_primary_requires_rigel_production_and_inventory_050(self):
        self.write()
        with patch('services.switch_firmware_inventory_storage.enabled', return_value=False):
            with self.assertRaises(SwitchJobsError):
                storage.enabled()
        with patch('services.switch_firmware_inventory_storage.enabled', return_value=True):
            self.assertTrue(storage.enabled())
            with patch.dict(os.environ, COMPUTERNAME='DEV'):
                with self.assertRaises(SwitchJobsError):
                    storage.enabled()

    def test_selected_scheduler_opens_no_sqlite_even_on_sql_error(self):
        self.write()
        settings = SchedulerSettings(database_path=self.directory / 'forbidden.sqlite3',
                                     firmware_dir=self.directory / 'firmware')
        with patch('services.switch_firmware_inventory_storage.enabled', return_value=True), \
             patch.object(storage, 'connect', side_effect=SwitchJobsError()), \
             patch('services.switch_update_v01.scheduler.sqlite3.connect') as sqlite:
            with self.assertRaises(SwitchJobsError):
                SwitchUpdateScheduler(settings, protector=XorProtector())
            sqlite.assert_not_called()
        self.assertFalse(settings.database_path.exists())

    def test_selected_process_rejects_disappearance_of_both_flags(self):
        scheduler = object.__new__(SwitchUpdateScheduler)
        scheduler._jobs_sql_selected = True
        with patch('services.switch_update_v01.scheduler.sqlite3.connect') as sqlite:
            with self.assertRaises(SwitchJobsError):
                scheduler._connect()
            sqlite.assert_not_called()

    def test_public_row_does_not_resolve_password_blob(self):
        class Row(dict):
            def __getitem__(self, key):
                if key in ('credential_blob', 'firmware_path'):
                    raise AssertionError('sensitive field resolved')
                return super().__getitem__(key)
        row = Row(id='j', scheduled_at_utc='2026-01-01T00:00:00+00:00',
                  credential_blob='secret', firmware_path='private', status='scheduled')
        public = SwitchUpdateScheduler._public_row(row)
        self.assertNotIn('credential_blob', public)
        self.assertNotIn('firmware_path', public)

    def scenario(self):
        from tests.unit.switch_update_scheduler_test import SchedulerTests
        scenario = SchedulerTests(methodName='runTest')
        scenario.setUp()
        self.addCleanup(scenario.doCleanups)
        return scenario

    def test_uncertain_create_commit_preserves_firmware_for_possibly_committed_job(self):
        scenario = self.scenario()
        original = scenario.scheduler._connect

        class Connection:
            def __init__(self):
                self.db = original()

            def execute(self, *args):
                return self.db.execute(*args)

            def commit(self):
                self.db.commit()
                error = SwitchJobsError()
                error.commit_uncertain = True
                raise error

            def close(self):
                self.db.close()

        with patch.object(scenario.scheduler, '_connect', side_effect=Connection):
            with self.assertRaises(SwitchJobsError):
                scenario.create()
        self.assertEqual(len(list(scenario.scheduler.scheduled_firmware_dir.glob('*.swi'))), 1)
        self.assertEqual(len(scenario.scheduler.list_schedules()), 1)

    def test_sql_loss_during_claimed_execution_preserves_artifact_and_blocks_executor(self):
        from datetime import datetime, timezone
        scenario = self.scenario()
        created = scenario.create()
        scenario.clock.value = datetime(2026, 9, 18, 12, 2, tzinfo=timezone.utc)
        executor = Mock(side_effect=AssertionError('must not execute device update'))
        scenario.scheduler.executor = executor
        with patch.object(scenario.scheduler, '_start_attempt', side_effect=SwitchJobsError()):
            with self.assertRaises(SwitchJobsError):
                scenario.scheduler.run_due_once()
        executor.assert_not_called()
        self.assertEqual(scenario.scheduler.get_schedule(created['id'])['status'], 'running')
        self.assertEqual(len(list(scenario.scheduler.scheduled_firmware_dir.glob('*.swi'))), 1)

    def test_interrupted_recovery_rolls_back_job_when_attempt_update_fails(self):
        from datetime import datetime, timezone
        scenario = self.scenario()
        created = scenario.create()
        scenario.clock.value = datetime(2026, 9, 18, 12, 2, tzinfo=timezone.utc)
        row = scenario.scheduler._claim_next_due()
        scenario.scheduler._start_attempt(row)
        original = scenario.scheduler._connect

        class Connection:
            def __init__(self):
                self.db = original()

            def execute(self, *args):
                return self.db.execute(*args)

            def executemany(self, *args):
                raise SwitchJobsError()

            def close(self):
                self.db.close()

        with patch.object(scenario.scheduler, '_connect', side_effect=Connection):
            with self.assertRaises(SwitchJobsError):
                scenario.scheduler.recover_interrupted()
        self.assertEqual(scenario.scheduler.get_schedule(created['id'])['status'], 'running')
        self.assertEqual(scenario.scheduler.get_history_detail(created['id'])['attempts'][0]['status'], 'running')

    def test_final_password_maintenance_is_throttled(self):
        scenario = self.scenario()
        session = Mock()
        with patch.object(storage, 'enabled', return_value=True), \
             patch.object(scenario.scheduler, '_connect', return_value=session), \
             patch.object(scenario.scheduler, 'cleanup_expired_drafts'), \
             patch.object(scenario.scheduler, '_cleanup_logs_if_due'), \
             patch('services.switch_update_v01.scheduler.time.monotonic', side_effect=[100, 100, 110]):
            scenario.scheduler.perform_maintenance()
            scenario.scheduler.perform_maintenance()
        session.cleanup_final_passwords.assert_called_once()


if __name__ == '__main__':
    unittest.main()
