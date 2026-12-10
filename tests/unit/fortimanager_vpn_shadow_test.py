import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from services import operational_fortimanager_vpns as shadow
from scripts.database.capture_fortimanager_vpns import encode
from scripts.database.import_fortimanager_vpns import build_catalog
from tests.unit.fortimanager_vpn_import_test import payload


class FortiManagerVPNShadowTest(unittest.TestCase):
    def setUp(self):
        self.catalog = build_catalog(encode(payload()))
        self.logger = MagicMock()
        self.addCleanup(patch.stopall)
        patch.object(shadow, '_last_key', None).start()
        self.enabled = patch.object(shadow, 'automatic_enabled', return_value=True).start()
        self.lock = patch.object(shadow, '_InterprocessFileLock').start()
        self.read = patch.object(shadow, 'read_current_catalog', return_value=self.catalog).start()
        self.connect = patch.object(shadow, 'connect_collector').start()
        self.write = patch.object(shadow, 'write_catalog', return_value='sincronizado').start()
        self.save = patch.object(shadow, 'save_status').start()

    def test_disabled_does_not_read_lock_connect_or_write_status(self):
        self.enabled.return_value = False
        self.assertFalse(shadow.poll_fortimanager_vpns(self.logger))
        for mock in (self.lock, self.read, self.connect, self.write, self.save):
            mock.assert_not_called()

    def test_flag_rechecked_after_lock_and_before_connect(self):
        for values in ([True, False], [True, True, False]):
            with self.subTest(values=values):
                self.enabled.side_effect = values
                self.assertFalse(shadow.poll_fortimanager_vpns(self.logger))
                self.connect.assert_not_called()

    def test_commit_precedes_status_and_unchanged_evidence_skips_sql(self):
        order = []
        self.connect.return_value.__exit__.side_effect = lambda *args: order.append('commit') or False
        self.save.side_effect = lambda *args: order.append('status')
        self.assertTrue(shadow.poll_fortimanager_vpns(self.logger))
        self.assertEqual(order, ['commit', 'status'])
        self.assertTrue(shadow.poll_fortimanager_vpns(self.logger))
        self.connect.assert_called_once_with()
        self.write.assert_called_once()
        self.save.assert_called_once_with(self.catalog, 'sincronizado')

    def test_unrelated_source_hash_change_does_not_write(self):
        shadow.poll_fortimanager_vpns(self.logger)
        self.catalog.payload['sha256_estado_operacional'] = '0' * 64
        self.assertTrue(shadow.poll_fortimanager_vpns(self.logger))
        self.connect.assert_called_once()

    def test_changed_evidence_retries_sql(self):
        shadow.poll_fortimanager_vpns(self.logger)
        self.catalog.payload['sha256_projecao'] = '0' * 64
        self.assertTrue(shadow.poll_fortimanager_vpns(self.logger))
        self.assertEqual(self.connect.call_count, 2)

    def test_disable_reenable_forces_database_validation(self):
        shadow.poll_fortimanager_vpns(self.logger)
        self.enabled.return_value = False
        shadow.poll_fortimanager_vpns(self.logger)
        self.enabled.return_value = True
        shadow.poll_fortimanager_vpns(self.logger)
        self.assertEqual(self.connect.call_count, 2)

    def test_commit_failure_has_no_success_status_and_is_retried(self):
        self.connect.return_value.__exit__.side_effect = RuntimeError('PRIVATE-SECRET')
        self.assertFalse(shadow.poll_fortimanager_vpns(self.logger))
        self.save.assert_not_called()
        self.assertIsNone(shadow._last_key)
        self.assertNotIn('PRIVATE', str(self.logger.warning.call_args))
        self.connect.return_value.__exit__.side_effect = None
        self.assertTrue(shadow.poll_fortimanager_vpns(self.logger))
        self.assertEqual(self.write.call_count, 2)

    def test_disabled_before_commit_requests_rollback(self):
        self.enabled.side_effect = [True, True, True, False]
        self.assertFalse(shadow.poll_fortimanager_vpns(self.logger))
        self.save.assert_not_called()
        self.assertIs(self.connect.return_value.__exit__.call_args.args[0], shadow.ImportErrorSafe)

    def test_invalid_source_or_lock_failure_cannot_reach_database(self):
        for mock in (self.read, self.lock.return_value.__enter__):
            with self.subTest(mock=mock):
                mock.side_effect = ValueError('PRIVATE-SECRET')
                self.assertFalse(shadow.poll_fortimanager_vpns(self.logger))
                self.connect.assert_not_called()
                self.save.assert_not_called()
                mock.side_effect = None

    def test_status_failure_does_not_mark_evidence_as_processed(self):
        self.save.side_effect = OSError('PRIVATE')
        self.assertFalse(shadow.poll_fortimanager_vpns(self.logger))
        self.assertIsNone(shadow._last_key)

    def test_status_is_atomic_private_and_preserves_attempt_time(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'status.json'
            with patch.object(shadow, 'save_status', self.real_save):
                shadow.save_status(self.catalog, 'sincronizado', path)
            text = path.read_text(encoding='utf-8')
            result = json.loads(text)
            self.assertNotIn('PRIVATE', text)
            self.assertTrue(result['sincronizacao_automatica_vpns'])
            self.assertEqual(result['coletado_em'], self.catalog.payload['vpns'][0]['coletado_em'])
            self.assertEqual(list(Path(directory).iterdir()), [path])

    real_save = staticmethod(shadow.save_status)

    def test_flag_requires_rigel_and_explicit_true(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'config.json'
            with patch.object(shadow, 'CONFIG_PATH', path), patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL'}):
                enabled = self.real_enabled
                self.assertFalse(enabled())
                for value, expected in ((True, True), (False, False), ('true', False), (1, False)):
                    path.write_text(json.dumps({'enabled': value}), encoding='utf-8-sig')
                    self.assertEqual(enabled(), expected)
                path.write_text('{bad', encoding='utf-8')
                self.assertFalse(enabled())
                path.write_text('{"enabled":true}', encoding='utf-8')
                with patch.dict('os.environ', {'COMPUTERNAME': 'OTHER'}):
                    self.assertFalse(enabled())

    real_enabled = staticmethod(shadow.automatic_enabled)

    def test_worker_is_singleton_background_and_not_started_off_rigel(self):
        with patch.object(shadow, '_worker', None), patch.object(shadow.threading, 'Thread') as thread:
            with patch.dict('os.environ', {'COMPUTERNAME': 'OTHER'}):
                self.assertIsNone(shadow.start_fortimanager_vpn_sync_worker(self.logger))
                thread.assert_not_called()
            with patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL'}):
                worker = shadow.start_fortimanager_vpn_sync_worker(self.logger)
                self.assertIs(shadow.start_fortimanager_vpn_sync_worker(self.logger), worker)
                thread.assert_called_once()
                self.assertTrue(thread.call_args.kwargs['daemon'])


if __name__ == '__main__':
    unittest.main()
