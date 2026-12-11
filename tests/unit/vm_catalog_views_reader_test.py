"""VM read hooks exclude access data and leave remote execution and mutation paths untouched."""

import ast
from copy import deepcopy
import unittest
from unittest.mock import MagicMock, patch

from services import vm_catalog_reader as reader
from tests.unit import vm_catalog_reader_test as fixtures
from tests.unit.operational_vm_catalog_test import vm
from tests.unit.vpn_manager_only_test import load_function


class VMCatalogViewsReaderTest(unittest.TestCase):
    setUp = fixtures.VMCatalogReaderTest.setUp
    prepare = fixtures.VMCatalogReaderTest.prepare
    load = fixtures.VMCatalogReaderTest.load
    record = fixtures.VMCatalogReaderTest.record

    def namespace(self, records=None):
        namespace = {'carregar_vms_cadastradas': lambda: deepcopy([vm()] if records is None else records),
                     'render_template': lambda template, **kwargs: kwargs, 'jsonify': lambda value: value,
                     'flash': MagicMock(), 'redirect': lambda url: url, 'url_for': lambda name: name}
        load_function('_vms_cadastro_leitura_sql', namespace)
        load_function('_sanitize_vm', namespace)
        return namespace

    def test_page_and_api_keep_unknown_absent_dates_and_only_safe_metadata_reaches_reader(self):
        self.load()
        namespace = self.namespace()
        page = load_function('listar_vms', namespace)
        api = load_function('api_listar_vms', namespace)
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            result = page()
            response = api()
        self.assertEqual(result, {'vms': [namespace['_sanitize_vm'](vm())], 'regionais': ['Rio de Janeiro']})
        self.assertEqual(response['vms'][0]['status'], 'Unknown')
        self.assertIsNone(response['vms'][0]['last_check'])
        self.assertNotIn('password', response['vms'][0])
        for call in project.call_args_list:
            self.assertTrue(set(call.args[0][0]) <= set(reader.FIELDS))
            for field in ('username', 'password', 'status', 'last_check', 'details'):
                self.assertNotIn(field, call.args[0][0])
        fetch.assert_not_called()

    def test_regional_filter_runs_before_projection_and_does_not_infer_rj_from_another_label(self):
        self.load()
        namespace = self.namespace([vm(), vm(id='OTHER_PRIVATE', regional='Other', ip='192.0.2.2')])
        function = load_function('api_listar_vms_regional', namespace)
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project:
            result = function('Rio de Janeiro')
        self.assertEqual(len(result['vms']), 1)
        self.assertEqual(len(project.call_args.args[0]), 1)
        self.assertEqual(project.call_args.args[0][0]['id'], vm()['id'])
        self.assertEqual(function('REG_RIO_DE_JANEIRO')['vms'], [])

    def test_report_preserves_unknown_technical_details_and_missing_id_never_populates_from_sql(self):
        self.load()
        record = vm(status='Running', last_check='NEWER_LOCAL', details={'value': 'LOCAL_PRIVATE'})
        namespace = self.namespace([record])
        function = load_function('vm_relatorio', namespace)
        result = function(record['id'])
        self.assertEqual(result, {'vm': namespace['_sanitize_vm'](record), 'vm_id': record['id']})
        with patch.object(reader, 'project_records') as project:
            self.assertEqual(function('MISSING'), 'listar_vms')
        project.assert_not_called()

    def test_optional_failure_and_unexpected_projected_fields_cannot_overwrite_observations_or_credentials(self):
        helper = load_function('_vms_cadastro_leitura_sql', {})
        record = vm(status='Unknown', last_check=None)
        with patch.object(reader, 'project_records', side_effect=RuntimeError('PRIVATE')):
            self.assertEqual(helper([record], audit_surface='vms'), [record])
        with patch.object(reader, 'project_records', return_value=[dict(self.record(), status='Running',
                          password='SQL_PRIVATE', last_check='SQL_DATE', details={'sql': True})]):
            self.assertEqual(helper([record], audit_surface='vms'), [record])

    def test_export_wires_metadata_before_dataframe_but_remote_and_write_routes_do_not(self):
        tree = ast.parse((reader.ROOT / 'web_config.py').read_text(encoding='utf-8'))
        callers = set()
        for function in (node for node in tree.body if isinstance(node, ast.FunctionDef)):
            if any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                   and node.func.id == '_vms_cadastro_leitura_sql' for node in ast.walk(function)):
                callers.add(function.name)
        self.assertEqual(callers, {'listar_vms', 'vm_relatorio', 'api_listar_vms', 'api_listar_vms_regional', 'api_relatorio_vms'})
        export = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'api_relatorio_vms')
        body = next(node for node in export.body if isinstance(node, ast.Try)).body
        self.assertIsInstance(body[0], ast.Assign)
        self.assertEqual(body[1].value.func.id, '_vms_cadastro_leitura_sql')
        self.assertEqual(body[1].value.keywords[0].value.value, 'exportacao_vms')

    def test_startup_is_optional_and_read_helper_never_queries_remotes(self):
        startup = ast.parse((reader.ROOT / 'run_web_service.py').read_text(encoding='utf-8'))
        imports = [node for node in ast.walk(startup) if isinstance(node, ast.ImportFrom) and node.module == 'services.vm_catalog_reader']
        self.assertEqual(len(imports), 1)
        self.assertTrue(any(isinstance(node, ast.Try) and imports[0] in node.body for node in ast.walk(startup)))


if __name__ == '__main__':
    unittest.main()
