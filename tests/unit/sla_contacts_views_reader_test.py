"""Only the contact display route projects SQL; writes and recipient mapping stay native."""

import ast
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from scripts.database.import_sla_contacts import CONTACT_COLUMNS
from services import sla_contacts_reader as reader
from tests.unit import sla_contacts_reader_test as fixtures
from tests.unit.vpn_manager_only_test import load_function


class SlaContactsViewsReaderTest(unittest.TestCase):
    setUp = fixtures.SlaContactsReaderTest.setUp
    prepare = fixtures.SlaContactsReaderTest.prepare
    load = fixtures.SlaContactsReaderTest.load
    record = fixtures.SlaContactsReaderTest.record

    def page(self, records=None, config=None):
        manager = SimpleNamespace(obter_configuracao=MagicMock(return_value=self.config if config is None else config),
                                  listar_registros=MagicMock(return_value=[self.record()] if records is None else records),
                                  REQUIRED_COLUMNS=CONTACT_COLUMNS)
        function = load_function('cadastro_emails_contatos', {
            'gerenciador_contatos_email': manager, 'render_template': lambda template, **kwargs: kwargs})
        return function, manager

    def test_page_projects_confirmed_values_without_changing_template_contract_or_row_index(self):
        self.load()
        records = [self.record()]
        original = deepcopy(records)
        function, manager = self.page(records)
        with patch.object(reader, 'fetch_snapshot') as fetch:
            result = function()
        self.assertEqual(result, {'config': self.config, 'registros': records, 'page_error': None,
                                  'required_columns': CONTACT_COLUMNS})
        self.assertEqual(records, original)
        self.assertEqual(result['registros'][0]['_row_index'], original[0]['_row_index'])
        manager.listar_registros.assert_called_once_with()
        fetch.assert_not_called()
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['cadastro_contatos']['fontes']['postgresql'], 1)

    def test_missing_workbook_configuration_and_read_failure_never_get_repopulated_from_sql(self):
        self.load()
        function, manager = self.page(config={})
        with patch.object(reader, 'project_records') as project:
            result = function()
        manager.listar_registros.assert_not_called()
        project.assert_not_called()
        self.assertEqual(result['registros'], [])
        function, manager = self.page()
        manager.listar_registros.side_effect = RuntimeError('existing read failure')
        with patch.object(reader, 'project_records') as project:
            result = function()
        project.assert_not_called()
        self.assertEqual(result['page_error'], 'existing read failure')
        self.assertEqual(result['registros'], [])

    def test_optional_sql_failure_keeps_current_workbook_records(self):
        self.load()
        records = [dict(self.record(), EMAIL_DIRETOR='EDITED_PRIVATE@example.test')]
        function, _ = self.page(records)
        with patch.object(reader, 'project_records', side_effect=RuntimeError('PRIVATE')):
            result = function()
        self.assertEqual(result['registros'], records)
        self.assertIsNone(result['page_error'])

    def test_recipient_mapping_api_uses_existing_manager_without_sql(self):
        manager = MagicMock()
        manager.localizar_registro.return_value = self.record()
        manager.montar_destinatarios.return_value = {'emails': ['CURRENT_PRIVATE@example.test']}
        function = load_function('api_mapeamento_emails_contatos', {
            'request': SimpleNamespace(args={'nome_regional': 'REGION', 'nome_reg_forti': 'REPORT'}),
            'gerenciador_contatos_email': manager, 'jsonify': lambda value: value})
        with patch.object(reader, 'project_records') as project:
            self.assertEqual(function(), {'success': True, 'mapeamento': manager.montar_destinatarios.return_value})
        project.assert_not_called()
        manager.localizar_registro.assert_called_once_with('REGION', 'REPORT')
        manager.montar_destinatarios.assert_called_once_with(self.record())

    def test_projection_import_only_in_display_route_and_startup_remains_optional(self):
        tree = ast.parse((reader.ROOT / 'web_config.py').read_text(encoding='utf-8'))
        callers = []
        for function in (node for node in tree.body if isinstance(node, ast.FunctionDef)):
            if any(isinstance(node, ast.ImportFrom) and node.module == 'services.sla_contacts_reader'
                   for node in ast.walk(function)):
                callers.append(function.name)
        self.assertEqual(callers, ['cadastro_emails_contatos'])
        startup = ast.parse((reader.ROOT / 'run_web_service.py').read_text(encoding='utf-8'))
        imports = [node for node in ast.walk(startup) if isinstance(node, ast.ImportFrom)
                   and node.module == 'services.sla_contacts_reader']
        self.assertEqual(len(imports), 1)
        self.assertTrue(any(isinstance(node, ast.Try) and imports[0] in node.body for node in ast.walk(startup)))


if __name__ == '__main__':
    unittest.main()
