"""Metadata hooks stay after access filtering and outside catalog mutation paths."""

import ast
from copy import deepcopy
import importlib.util
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from services import regional_metadata_reader as reader
from tests.unit import regional_metadata_reader_test as fixtures
from tests.unit.vpn_manager_only_test import load_function


class RegionalMetadataViewsReaderTest(unittest.TestCase):
    setUp = fixtures.RegionalMetadataReaderTest.setUp
    prepare = fixtures.RegionalMetadataReaderTest.prepare
    load = fixtures.RegionalMetadataReaderTest.load
    record = fixtures.RegionalMetadataReaderTest.record

    def map_setup(self):
        spec = importlib.util.spec_from_file_location('_metadata_map_scope', reader.ROOT / 'regional_access.py')
        access = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'config': SimpleNamespace(PROJECT_ROOT=self.root)}):
            spec.loader.exec_module(access)
        access.access_scope = lambda *args: {'allowed': {'REG_PRIVATE'}, 'corporate': False, 'full_view': False}
        namespace = {'_current_user_groups': lambda: ['synthetic'],
                     '_available_regional_codes': lambda: ['REG_PRIVATE', 'REG_DENIED'],
                     'filter_map_payload': access.filter_map_payload,
                     'fortimanager_vpn_reader': SimpleNamespace(project_records=lambda records, **kwargs: deepcopy(records)),
                     '_mapa_projetar_switches_leitura': lambda *args, **kwargs: False,
                     '_mapa_projetar_links_leitura': lambda *args, **kwargs: False,
                     '_mapa_projetar_firewalls_leitura': lambda *args, **kwargs: False,
                     '_mapa_projetar_antenas_leitura': lambda *args, **kwargs: None,
                     '_mapa_recalcular_regionais': MagicMock()}
        load_function('_regional_metadata_leitura_sql', namespace)
        function = load_function('_mapa_filtrar_payload_leitura', namespace)
        payload = {'regionais': [{**self.record(), 'servidores': [], 'vpns': [], 'status': 'maintenance'},
                                 {**self.record(), 'codigo': 'REG_DENIED', 'servidores': [], 'vpns': []}],
                   'unmapped': {}, 'cache_atualizado_em': 'unchanged-clock'}
        return namespace, function, payload

    def test_map_neural_export_project_only_authorized_existing_regionals(self):
        self.load()
        namespace, function, payload = self.map_setup()
        original = deepcopy(payload)
        for surface in ('mapa', 'fluxo_neural', 'exportacao_fluxo_neural'):
            with patch('services.wlan_reader.enabled', return_value=False), \
                    patch('services.ap_radio_reader.enabled', return_value=False), \
                    patch.object(reader, 'project_record', wraps=reader.project_record) as project, \
                    patch.object(reader, 'fetch_snapshot') as fetch:
                result = function(payload, audit_surface=surface)
            self.assertEqual(len(result['regionais']), 1)
            self.assertEqual(result['regionais'][0]['codigo'], 'REG_PRIVATE')
            self.assertEqual(result['regionais'][0]['status'], 'maintenance')
            self.assertEqual(result['cache_atualizado_em'], 'unchanged-clock')
            self.assertEqual(project.call_count, 1)
            self.assertEqual(project.call_args.args[0]['codigo'], 'REG_PRIVATE')
            self.assertEqual(reader.read_audit_snapshot()['por_superficie'][surface]['fontes']['postgresql'], 1)
            fetch.assert_not_called()
        self.assertEqual(payload, original)
        namespace['_mapa_recalcular_regionais'].assert_not_called()

    def test_cards_and_detail_project_only_existing_display_fields(self):
        self.load()
        helper = load_function('_regional_metadata_leitura_sql', {})
        record = {'codigo': 'REG_PRIVATE', 'nome': 'NAME_PRIVATE', 'descricao': 'ADDRESS_PRIVATE',
                  'servidores': [{'status': 'offline'}], 'contatos': ['LOCAL_PRIVATE']}
        for surface in ('regionais', 'detalhe_regional'):
            self.assertEqual(helper(record, audit_surface=surface), record)
            self.assertEqual(reader.read_audit_snapshot()['por_superficie'][surface]['fontes']['postgresql'], 1)
        self.assertNotIn('uf', record)

    def test_optional_failure_keeps_original_display_object(self):
        helper = load_function('_regional_metadata_leitura_sql', {})
        original = self.record()
        with patch.object(reader, 'project_record', side_effect=RuntimeError('PRIVATE')):
            self.assertIs(helper(original, audit_surface='regionais'), original)

    def test_catalog_scope_matching_and_editing_are_not_projected(self):
        tree = ast.parse((reader.ROOT / 'web_config.py').read_text(encoding='utf-8'))
        for name in ('_display_regional_catalog', '_available_regional_codes', '_current_access_scope',
                     '_mapa_encontrar_regional_por_nome', 'editar_regional', '_coletar_dados_preventiva_regional'):
            function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
            self.assertNotIn('_regional_metadata_leitura_sql',
                             {node.func.id for node in ast.walk(function)
                              if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)})
        for surface in ('regionais', 'detalhe_regional'):
            calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                     and isinstance(node.func, ast.Name) and node.func.id == '_regional_metadata_leitura_sql'
                     and any(keyword.arg == 'audit_surface' and isinstance(keyword.value, ast.Constant)
                             and keyword.value.value == surface for keyword in node.keywords)]
            self.assertEqual(len(calls), 1)

    def test_startup_optional_and_no_central_catalog_hook(self):
        tree = ast.parse((reader.ROOT / 'run_web_service.py').read_text(encoding='utf-8'))
        imports = [node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                   and node.module == 'services.regional_metadata_reader']
        self.assertEqual(len(imports), 1)
        self.assertTrue(any(isinstance(node, ast.Try) and imports[0] in node.body for node in ast.walk(tree)))


if __name__ == '__main__':
    unittest.main()
