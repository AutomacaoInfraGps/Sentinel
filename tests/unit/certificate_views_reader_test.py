"""Certificate page hooks keep time formatting and explicit collection unchanged."""

import ast
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from services import certificate_reader as reader
from tests.unit.operational_certificate_postgres_audit_test import raw
from tests.unit.vpn_manager_only_test import load_function


class CertificateViewsReaderTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('services.certificate_report_storage.enabled', return_value=False))

    def namespace(self, path):
        ns = {'CERTIFICATES_DATA_FILE': path, 'json': json, 'os': os, 're': re,
              'datetime': datetime, 'timedelta': timedelta, 'timezone': timezone,
              '_log_certificados': MagicMock(), 'render_template': lambda template, **kwargs: kwargs}
        for name in ('_parse_certificate_expiration', '_describe_certificate_issuer', '_load_certificate_inventory'):
            load_function(name, ns)
        return ns

    def test_page_uses_optional_reader_and_keeps_entire_rendered_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'report.json'
            path.write_bytes(raw())
            ns = self.namespace(path)
            baseline = ns['_load_certificate_inventory']()
            page = load_function('validade_certificados', ns)
            with patch.object(reader, 'project_payload', side_effect=lambda payload, **kwargs: payload) as project:
                result = page()
            self.assertEqual(result, {'inventory': baseline})
            project.assert_called_once_with(json.loads(raw()), audit_surface='validade_certificados')
            cert = result['inventory']['certificates'][0]
            self.assertEqual(cert['expiration_date'], '01/01/2027')
            self.assertEqual(cert['expiration_time'], '00:00:00 UTC')

    def test_optional_reader_failure_preserves_native_output_and_no_default_call(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'report.json'
            path.write_bytes(raw(notAfter='2020-01-01T00:00:00Z'))
            ns = self.namespace(path)
            with patch.object(reader, 'project_payload', side_effect=RuntimeError('PRIVATE')) as project:
                baseline = ns['_load_certificate_inventory']()
                project.assert_not_called()
                self.assertEqual(ns['_load_certificate_inventory'](validate_sql=True), baseline)
            self.assertEqual(baseline['certificates'][0]['status'], 'expired')

    def test_real_reader_validates_sql_metadata_before_existing_date_formatting(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'report.json'
            path.write_bytes(raw(notAfter='2020-01-01T00:00:00Z'))
            rows = reader.build_certificate_catalog(path.read_bytes()).rows
            ns = self.namespace(path)
            baseline = ns['_load_certificate_inventory']()
            with patch.object(reader, 'enabled', return_value=True), \
                    patch.object(reader, '_snapshot', rows), patch.object(reader, '_loaded_at', 100), \
                    patch.object(reader, 'monotonic', return_value=101), patch.object(reader, '_surfaces', {}), \
                    patch.object(reader, 'fetch_snapshot') as fetch:
                result = load_function('validade_certificados', ns)()
                self.assertEqual(result['inventory'], baseline)
                self.assertEqual(reader.read_audit_snapshot()['por_superficie']['validade_certificados']['fontes'],
                                 {'postgresql': 1, 'cache_local': 0})
                fetch.assert_not_called()

    def test_missing_or_invalid_source_not_populated_from_sql(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'report.json'
            ns = self.namespace(path)
            with patch.object(reader, 'project_payload') as project:
                result = ns['_load_certificate_inventory'](validate_sql=True)
                self.assertEqual(result['state'], 'missing')
                self.assertEqual(result['certificates'], [])
                path.write_text('bad')
                result = ns['_load_certificate_inventory'](validate_sql=True)
                self.assertEqual(result['state'], 'unreadable')
                self.assertEqual(result['certificates'], [])
                project.assert_not_called()

    def test_refresh_action_still_runs_native_collector_and_does_not_enable_reader(self):
        tree = ast.parse((reader.ROOT / 'web_config.py').read_text(encoding='utf-8'))
        refresh = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'api_certificados_refresh')
        calls = [node for node in ast.walk(refresh) if isinstance(node, ast.Call)]
        loader = [node for node in calls if isinstance(node.func, ast.Name) and node.func.id == '_load_certificate_inventory']
        self.assertEqual(len(loader), 1)
        self.assertFalse(loader[0].keywords)
        self.assertTrue(any(isinstance(node.func, ast.Attribute) and node.func.attr == 'run' for node in calls))
        callers = [node.name for node in tree.body if isinstance(node, ast.FunctionDef) and any(
            isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == '_load_certificate_inventory'
            and call.keywords for call in ast.walk(node))]
        self.assertEqual(callers, ['validade_certificados'])

    def test_startup_is_optional(self):
        tree = ast.parse((reader.ROOT / 'run_web_service.py').read_text(encoding='utf-8'))
        imports = [node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module == 'services.certificate_reader']
        self.assertEqual(len(imports), 1)
        self.assertTrue(any(isinstance(node, ast.Try) and imports[0] in node.body for node in ast.walk(tree)))


if __name__ == '__main__':
    unittest.main()
