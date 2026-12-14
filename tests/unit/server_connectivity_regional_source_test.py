from concurrent.futures import Future
from contextlib import ExitStack, redirect_stdout, redirect_stderr
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from scripts.database import capture_server_connectivity as capture
from services import regional_structure_storage as storage
from services import server_connectivity as monitor
from services.regional_structure_repository import RegionalStructureError, StructureSnapshot
from tests.unit.server_connectivity_capture_test import CaptureTests, NOW


class ConnectivityRegionalSourceTest(unittest.TestCase):
    setUp_files = CaptureTests.setUp
    write_catalog = CaptureTests.write_catalog
    write_observation = CaptureTests.write_observation
    payload = CaptureTests.payload

    def setUp(self):
        self.setUp_files()
        self.sql = deepcopy(self.catalog)
        self.sql['regionais']['REG_TEST']['servidores'][0]['password'] = {
            'credential_ref': 'regional/private/reference'}
        self.catalog_path.unlink()
        self.repo = Mock()
        self.repo.read.side_effect = lambda: StructureSnapshot(7, deepcopy(self.sql))
        original = Path.read_bytes
        def read(path):
            if path == self.catalog_path:
                raise AssertionError('Retired JSON must not be accessed')
            return original(path)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(storage, 'enabled', return_value=True))
        stack.enter_context(patch.object(storage, 'SOURCE_PATH', self.catalog_path))
        stack.enter_context(patch.object(storage, 'RegionalStructureRepository', return_value=self.repo))
        stack.enter_context(patch.object(Path, 'read_bytes', read))
        stack.enter_context(patch('core.secret_store.JsonSecretStore', side_effect=AssertionError('No vault')))

    def test_capture_uses_versioned_sql_identity_projection_without_json_or_secrets(self):
        payload = self.payload()
        self.assertEqual(capture.validate_capture(capture._encode(payload)), payload)
        self.assertEqual(self.repo.read.call_count, 2)
        source = storage.capture_connectivity_source(self.catalog_path)
        projected = json.loads(source.content)
        self.assertEqual(projected['regionais']['REG_TEST']['servidores'], [{'id': 'id-1', 'ip': '192.0.2.1'}])
        for secret in ('PRIVATE-NAME', 'PRIVATE-SECRET', 'regional/private/reference', 'password'):
            self.assertNotIn(secret, source.content.decode())
            self.assertNotIn(secret, capture._encode(payload).decode())
        self.assertFalse(self.catalog_path.exists())

    def test_revision_or_content_change_during_capture_is_rejected(self):
        for revision, alter in ((8, False), (7, True)):
            changed = deepcopy(self.sql)
            if alter:
                changed['regionais']['REG_TEST']['servidores'][0]['ip'] = '192.0.2.2'
            self.repo.read.side_effect = [StructureSnapshot(7, deepcopy(self.sql)), StructureSnapshot(revision, changed)]
            with self.assertRaises(capture.CaptureError):
                self.payload()

    def test_sql_failure_or_alternative_path_never_uses_file_fallback(self):
        self.repo.read.side_effect = RegionalStructureError()
        with self.assertRaises(RegionalStructureError):
            self.payload()
        with self.assertRaises(RegionalStructureError):
            storage.capture_connectivity_source(self.root / 'other.json')
        self.assertFalse(self.catalog_path.exists())

    def test_backend_transition_is_rejected(self):
        source = storage.capture_connectivity_source(self.catalog_path)
        with patch.object(storage, 'enabled', return_value=False), self.assertRaises(RegionalStructureError):
            storage.connectivity_source_unchanged(self.catalog_path, source)

    def test_monitor_reads_sql_targets_without_opening_json_or_resolving_credentials(self):
        result = Future()
        result.set_result({'coleta_status_confirmada': True})
        with patch.object(monitor, 'ROOT', self.directory), patch.object(monitor, 'submit', return_value=result) as submit, \
                patch.object(monitor, 'request_sync') as notify:
            status = monitor.poll_catalog(self.catalog_path)
        submit.assert_called_once_with('192.0.2.1', max_age=0, notify=False)
        notify.assert_called_once_with()
        self.assertEqual(status['confirmados'], 1)
        raw = (self.directory / '_monitor_status.json').read_text()
        for secret in ('192.0.2.1', 'PRIVATE', 'credential_ref'):
            self.assertNotIn(secret, raw)

    def test_monitor_never_probes_if_sql_read_or_revision_check_fails(self):
        for sequence in (RegionalStructureError(), [StructureSnapshot(7, self.sql), StructureSnapshot(8, self.sql)]):
            self.repo.read.side_effect = sequence
            with patch.object(monitor, 'ROOT', self.directory), patch.object(monitor, 'submit') as submit:
                with self.assertRaises((RegionalStructureError, ValueError)):
                    monitor.poll_catalog(self.catalog_path)
            submit.assert_not_called()
        self.assertFalse((self.directory / '_monitor_status.json').exists())

    def test_cli_does_not_label_a_sql_source_as_no_database_access(self):
        payload = self.payload()
        with patch.object(capture, 'capture_current', return_value=payload), redirect_stdout(StringIO()) as output:
            self.assertEqual(capture.main([]), 0)
        report = json.loads(output.getvalue())
        self.assertTrue(report['postgresql_acessado'])
        self.assertEqual(report['origem_catalogo_regional'], 'postgresql')
        self.assertFalse(report['hardware_consultado'])

    def test_cli_rejects_a_backend_transition_instead_of_reporting_the_wrong_source(self):
        payload = self.payload()
        with patch.object(capture, 'capture_current', return_value=payload), \
                patch.object(storage, 'enabled', side_effect=[True, False]), \
                redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()):
            self.assertEqual(capture.main([]), 1)
        self.assertEqual(output.getvalue(), '')

    def test_automatic_publisher_consumes_the_same_primary_capture(self):
        from services import operational_server_connectivity as publisher
        with patch.object(publisher, 'PROJECT_ROOT', self.root):
            catalog = publisher.read_current_catalog(NOW)
        self.assertEqual(len(catalog.payload['observacoes']), 1)
        self.assertEqual(self.repo.read.call_count, 2)


if __name__ == '__main__':
    unittest.main()
