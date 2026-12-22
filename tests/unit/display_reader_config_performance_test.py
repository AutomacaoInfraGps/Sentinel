"""Exercise actual projections; configuration reads must scale by request, not row."""

from contextlib import ExitStack
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from flask import Flask
from services import link_reader, regional_metadata_reader, server_catalog_reader
from services.request_timing import configure_request_timing


class DisplayConfigReadTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'read.json'
        self.path.write_text(json.dumps({'enabled': True}))

    def test_77_server_projections_read_config_once_with_identical_output(self):
        reader = server_catalog_reader
        record = {'id': 'one', 'regional': 'REG_TESTE', 'ip': '192.0.2.1'}
        expected = dict.fromkeys(reader.FIELDS)
        expected['ip'] = record['ip']
        with ExitStack() as stack:
            stack.enter_context(patch.object(reader, 'CONFIG_PATH', self.path))
            stack.enter_context(patch.object(reader, 'allowed_runtime', return_value=True))
            stack.enter_context(patch.object(reader, '_loaded_at', monotonic()))
            stack.enter_context(patch.object(reader, '_snapshot', {('REG_TESTE', 'one'): expected}))
            enabled = stack.enter_context(patch.object(reader, 'enabled', wraps=reader.enabled))
            with self.app.test_request_context('/notifications'):
                for _ in range(77):
                    self.assertEqual(reader.project_record(record, audit_surface='notificacoes'), record)
                self.assertEqual(enabled.call_count, 1)
            with self.app.test_request_context('/notifications'):
                reader.project_record(record, audit_surface='notificacoes')
            self.assertEqual(enabled.call_count, 2)

    def test_52_regional_projections_read_config_once_without_changing_fields(self):
        reader = regional_metadata_reader
        record = {'codigo': 'REG_TESTE', **dict.fromkeys(reader.METADATA_FIELDS, 'synthetic')}
        row = ('REG_TESTE', *[record[field] for field in reader.METADATA_FIELDS])
        with patch.object(reader, 'CONFIG_PATH', self.path), patch.object(reader, 'allowed_runtime', return_value=True), \
                patch.object(reader, '_loaded_at', monotonic()), \
                patch.object(reader, '_snapshot', SimpleNamespace(rows=[row])), \
                patch.object(reader, 'enabled', wraps=reader.enabled) as enabled:
            with self.app.test_request_context('/regions'):
                for _ in range(52):
                    self.assertEqual(reader.project_record(record, audit_surface='regionais'), record)
            self.assertEqual(enabled.call_count, 1)

    def test_52_link_batches_read_config_once_preserve_inputs(self):
        reader = link_reader
        records = [{'id': 'one', 'regional': 'REG_TESTE', 'status': 'offline'}]
        with patch.object(reader, 'CONFIG_PATH', self.path), patch.object(reader, 'allowed_runtime', return_value=True), \
                patch.object(reader, '_loaded_at', monotonic()), patch.object(reader, '_snapshot', {}), \
                patch.object(reader, 'enabled', wraps=reader.enabled) as enabled:
            with self.app.test_request_context('/regions'):
                for _ in range(52):
                    self.assertEqual(reader.project_records(deepcopy(records), audit_surface='regionais'), records)
            self.assertEqual(enabled.call_count, 1)

    def test_all_readers_refresh_next_request_even_with_shared_app_context(self):
        for reader in (server_catalog_reader, regional_metadata_reader, link_reader):
            with self.subTest(reader=reader.__name__), patch.object(reader, 'enabled', side_effect=[True, False]) as enabled:
                with self.app.app_context():
                    with self.app.test_request_context('/one'):
                        self.assertTrue(reader._display_enabled())
                        self.assertTrue(reader._display_enabled())
                    with self.app.test_request_context('/two'):
                        self.assertFalse(reader._display_enabled())
                self.assertEqual(enabled.call_count, 2)

    def test_cli_and_background_reads_are_fresh_and_failures_not_cached(self):
        for reader in (server_catalog_reader, regional_metadata_reader, link_reader):
            with self.subTest(reader=reader.__name__), patch.object(reader, 'enabled', side_effect=[True, False]) as enabled:
                self.assertTrue(reader._display_enabled())
                self.assertFalse(reader._display_enabled())
                self.assertEqual(enabled.call_count, 2)
            with patch.object(reader, 'enabled', side_effect=[RuntimeError(), True]):
                with self.app.test_request_context('/one'):
                    with self.assertRaises(RuntimeError):
                        reader._display_enabled()
                    self.assertTrue(reader._display_enabled())

    def test_diagnostic_hooks_removed_and_no_cprofile_import_during_request(self):
        configure_request_timing(self.app)
        self.app.add_url_rule('/login', 'login', lambda: 'ok', methods=['POST'])
        with patch('cProfile.Profile', side_effect=AssertionError('Profiler must not run')):
            self.assertEqual(self.app.test_client().post('/login').data, b'ok')

    def test_cached_configuration_does_not_extend_snapshot_validity(self):
        reader = server_catalog_reader
        record = {'id': 'one', 'regional': 'REG_TESTE', 'ip': '192.0.2.1'}
        expected = dict.fromkeys(reader.FIELDS)
        expected['ip'] = record['ip']
        with patch.object(reader, 'enabled', return_value=True) as enabled, \
                patch.object(reader, '_loaded_at', 100), \
                patch.object(reader, '_snapshot', {('REG_TESTE', 'one'): expected}), \
                patch.object(reader, 'monotonic', return_value=100) as clock:
            with self.app.test_request_context('/notifications'):
                self.assertIsNotNone(reader._lookup(record, None))
                clock.return_value = 100 + reader.SNAPSHOT_TTL_SECONDS + 1
                self.assertIsNone(reader._lookup(record, None))
                enabled.assert_called_once()


if __name__ == '__main__':
    unittest.main()
