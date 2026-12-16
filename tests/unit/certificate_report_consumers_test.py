import ast
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import sys
import threading
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from jinja2 import Environment, FileSystemLoader, select_autoescape

import coleta_dados_acraby as collector
from services import certificate_reader
from services import certificate_report_storage as storage
from tests.unit import certificate_report_storage_test as fixtures
from tests.unit.certificate_report_repository_test import sample
from tests.unit import certificate_views_reader_test as views
from tests.unit.vpn_manager_only_test import load_function


class CertificateReportConsumersTest(unittest.TestCase):
    configure = fixtures.CertificateReportStorageTest.configure

    def setUp(self):
        fixtures.CertificateReportStorageTest.setUp(self)
        self.enterContext(patch.object(collector, 'OUTPUT_FILE', self.source))
        self.credentials = self.enterContext(patch.object(collector, 'load_credentials', return_value={
            'username': 'PRIVATE_USER', 'password': 'PRIVATE_PASSWORD'}))
        self.remote = self.enterContext(patch.object(collector, 'run_remote_powershell', return_value=sample()))
        self.log = self.enterContext(patch.object(collector, 'log_error'))

    def run_collector(self):
        output = StringIO()
        code = 0
        with redirect_stdout(output):
            try:
                collector.main()
            except SystemExit as error:
                code = error.code
        return code, output.getvalue()

    def test_collector_captures_revision_before_credentials_and_remote_then_publishes_sql(self):
        self.configure()
        events = []
        begin, publish = storage.begin, storage.publish
        with patch.object(storage, 'begin', side_effect=lambda path: (events.append('begin'), begin(path))[1]), \
                patch.object(storage, 'publish', side_effect=lambda *args: (events.append('publish'), publish(*args))[1]):
            self.credentials.side_effect = lambda: (events.append('credentials'), {'username': 'private', 'password': 'secret'})[1]
            self.remote.side_effect = lambda *args: (events.append('remote'), sample())[1]
            code, output = self.run_collector()
        self.assertEqual(code, 0)
        self.assertEqual(events, ['begin', 'credentials', 'remote', 'publish'])
        self.assertIn('PostgreSQL', output)
        self.assertNotIn('PRIVATE', output)
        self.assertEqual(self.repo.read().revision, 2)
        self.assertFalse(self.source.exists())

    def test_unavailable_sql_blocks_before_reading_credentials_or_contacting_host(self):
        self.configure()
        self.db.row = None
        self.assertEqual(self.run_collector()[0], 5)
        self.credentials.assert_not_called()
        self.remote.assert_not_called()

    def test_remote_failure_none_invalid_or_credential_failure_preserves_report(self):
        self.configure()
        before = deepcopy(self.db.row)
        for response, error, expected in ((None, None, 3), ('invalid', None, 4),
                                          ([None], None, 4), (None, RuntimeError('PRIVATE_PASSWORD'), 2)):
            self.remote.return_value, self.remote.side_effect = response, error
            code, output = self.run_collector()
            self.assertEqual(code, expected)
            self.assertEqual(self.db.row, before)
            self.assertNotIn('PRIVATE_PASSWORD', output)
        self.credentials.side_effect = RuntimeError('PRIVATE')
        self.assertEqual(self.run_collector()[0], 1)
        self.assertEqual(self.db.row, before)

    def test_confirmed_empty_collection_is_published_but_failed_commit_is_not_success(self):
        self.configure()
        self.remote.return_value = []
        self.assertEqual(self.run_collector()[0], 0)
        self.assertEqual(self.repo.read().payload, [])
        self.db.fail_commit = True
        code, output = self.run_collector()
        self.assertEqual(code, 5)
        self.assertNotIn('publicado', output)
        self.assertEqual(self.db.row, (1, 2, []))
        self.assertFalse(self.source.exists())

    def test_concurrent_collector_cannot_overwrite_newer_report(self):
        self.configure()
        def remote(*args):
            self.repo.save(sample()[:1], expected_revision=1)
            return []
        self.remote.side_effect = remote
        code, output = self.run_collector()
        self.assertEqual(code, 5)
        self.assertEqual(self.repo.read().payload, sample()[:1])
        self.assertNotIn('publicado', output)

    def test_legacy_collector_keeps_json_contract_and_uses_no_sql(self):
        code, output = self.run_collector()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(self.source.read_text(encoding='utf-8')),
                         [collector.normalize_cert_entry(item) for item in sample()])
        self.factory.assert_not_called()
        self.assertNotIn('PostgreSQL', output)

    def test_page_reads_sql_without_json_and_keeps_temporal_classification(self):
        self.configure()
        self.repo.save([{'subject': 'PRIVATE', 'notAfter': '2020-01-01T00:00:00Z'},
                        {'notAfter': '2020-01-01T00:00:00'}], expected_revision=1)
        namespace = views.CertificateViewsReaderTest().namespace(self.source)
        with patch.object(certificate_reader, 'project_payload') as optional:
            inventory = namespace['_load_certificate_inventory'](validate_sql=True)
        self.assertEqual(inventory['state'], 'ready')
        self.assertEqual([row['status'] for row in inventory['certificates']], ['expired', 'unknown'])
        self.assertIn('15/12/2026', inventory['updated_at'])
        self.assertEqual(inventory['storage'], 'postgresql')
        self.assertFalse(self.source.exists())
        optional.assert_not_called()

    def test_page_sql_error_is_unavailable_not_empty_and_does_not_fallback(self):
        self.configure()
        self.source.write_text(json.dumps(sample()))
        self.db.row = None
        namespace = views.CertificateViewsReaderTest().namespace(self.source)
        inventory = namespace['_load_certificate_inventory'](validate_sql=True)
        self.assertEqual(inventory['state'], 'unavailable')
        self.assertEqual(inventory['certificates'], [])
        self.assertIsNone(inventory['updated_at'])
        namespace['_log_certificados'].assert_called_once_with('read', 'nao_inicializado')

    def test_template_distinguishes_persistence_time_and_unavailable_from_empty(self):
        self.configure()
        environment = Environment(loader=FileSystemLoader(storage.ROOT / 'templates'),
                                  autoescape=select_autoescape())
        template = environment.get_template('components/certificate_inventory.html')
        namespace = views.CertificateViewsReaderTest().namespace(self.source)
        html = template.render(inventory=namespace['_load_certificate_inventory']())
        self.assertIn('Relat\u00f3rio persistido em', html)
        self.assertNotIn('Arquivo atualizado em', html)
        self.db.row = None
        html = template.render(inventory=namespace['_load_certificate_inventory']())
        self.assertIn('Nenhuma aus\u00eancia de certificados foi confirmada', html)
        self.assertNotIn('Nenhum certificado no relat\u00f3rio', html)

    def test_optional_legacy_reader_is_disabled_and_never_opens_json_when_primary(self):
        self.configure()
        with patch.object(certificate_reader, 'allowed_runtime', return_value=True), \
                patch.object(Path, 'read_bytes', side_effect=AssertionError('No JSON source')):
            self.assertFalse(certificate_reader.enabled())
            with self.assertRaises(certificate_reader.CertificateReadError):
                certificate_reader.fetch_snapshot()

    def test_refresh_route_uses_sql_inventory_after_collector_without_json(self):
        self.configure()
        (self.root / 'coleta_dados_acraby.py').write_text('# synthetic executable presence')
        namespace = views.CertificateViewsReaderTest().namespace(self.source)
        subprocess = Mock()
        subprocess.run.return_value = Mock(returncode=0)
        namespace.update(base_dir=self.root, sys=sys, subprocess=subprocess,
                         _certificate_refresh_lock=threading.Lock(), jsonify=lambda value: value,
                         _certificate_refresh_error=Mock())
        refresh = load_function('api_certificados_refresh', namespace)
        response = refresh()
        self.assertEqual(response['status'], 'success')
        self.assertEqual(response['html']['inventory']['storage'], 'postgresql')
        namespace['_log_certificados'].assert_called_once_with('success')
        namespace['_certificate_refresh_error'].assert_not_called()
        subprocess.run.assert_called_once()
        self.assertFalse(self.source.exists())

    def test_refresh_still_requires_login_and_operator_permission(self):
        source = (storage.ROOT / 'web_config.py').read_text(encoding='utf-8-sig')
        tree = ast.parse(source)
        refresh = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'api_certificados_refresh')
        self.assertIn('login_required', [node.id for node in refresh.decorator_list if isinstance(node, ast.Name)])
        allowed = next(node.value for node in tree.body if isinstance(node, ast.Assign) and any(
            isinstance(name, ast.Name) and name.id == '_OPERATOR_ONLY_ENDPOINTS' for name in node.targets))
        self.assertIn('api_certificados_refresh', ast.literal_eval(allowed))
