"""AST-isolated real consumers; no application imports, equipment or operational data."""

import ast
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from services import regional_structure_storage as storage
from services.regional_structure_repository import RegionalStructureError, StructureSnapshot


ROOT = Path(__file__).resolve().parents[2]


def load_function(filename, name, namespace):
    module = ast.parse((ROOT / filename).read_text(encoding='utf-8-sig'))
    node = next(item for item in module.body if isinstance(item, ast.FunctionDef) and item.name == name)
    node.decorator_list = []
    exec(compile(ast.Module(body=[node], type_ignores=[]), filename, 'exec'), namespace)
    return namespace[name]


class RegionalStructureConsumersTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / 'estrutura_regionais.json'
        self.payload = {'regionais': {'REG_RIO_DE_JANEIRO': {'nome': 'Synthetic',
            'links': [{'id': 'l1', 'ativo': True}, {'id': 'l2', 'ativo': False}],
            'servidores': [{'id': 's1', 'senha': {'credential_ref': 'synthetic/password'}}]}}}
        self.repo = Mock()
        self.repo.read.side_effect = lambda: StructureSnapshot(1, deepcopy(self.payload))
        for target, kwargs in (
            ('services.regional_structure_storage.enabled', {'return_value': True}),
            ('services.regional_structure_storage.SOURCE_PATH', {'new': self.source}),
            ('services.regional_structure_storage.RegionalStructureRepository', {'return_value': self.repo}),
        ):
            mock = patch(target, **kwargs)
            mock.start()
            self.addCleanup(mock.stop)

    def namespace(self):
        return {'PROJECT_ROOT': self.root,
                '_FORTIGATE_PARA_REGIONAL': {'RJ': 'REG_RIO_DE_JANEIRO'},
                '_obter_links_internet_exibicao': lambda info: info.get('links', []),
                '_remover_prefixo_regional': lambda name: name,
                '_gerar_tokens_regional': lambda name: {name},
                '_identidade_principal_regional': lambda name: name,
                'servidores_configurados': []}

    def test_sql_metadata_does_not_probe_source_or_resolve_vault(self):
        with patch.object(Path, 'exists', side_effect=AssertionError('No local probe')), \
                patch.object(Path, 'read_text', side_effect=AssertionError('No local read')), \
                patch('core.secret_store.JsonSecretStore') as vault:
            self.assertTrue(storage.source_available(self.source))
            payload = storage.read_structure(self.source)
        vault.assert_not_called()
        self.assertEqual(payload, self.payload)
        payload['regionais'].clear()
        self.assertEqual(storage.read_structure(self.source), self.payload)

    def test_sql_error_is_not_a_local_read_or_empty_success(self):
        self.source.write_text(json.dumps(self.payload), encoding='utf-8')
        self.repo.read.side_effect = RegionalStructureError()
        with patch.object(Path, 'read_text', side_effect=AssertionError('No fallback')), \
                self.assertRaises(RegionalStructureError):
            storage.read_structure(self.source)

    def test_legacy_reader_preserves_original_data_and_missing_file_semantics(self):
        with patch.object(storage, 'enabled', return_value=False):
            self.assertFalse(storage.source_available(self.source))
            with self.assertRaises(FileNotFoundError):
                storage.read_structure(self.source)
            self.source.write_text(json.dumps(self.payload), encoding='utf-8')
            self.assertTrue(storage.source_available(self.source))
            self.assertEqual(storage.read_structure(self.source), self.payload)
        self.repo.read.assert_not_called()

    def test_custom_source_in_sql_is_rejected(self):
        with self.assertRaises(RegionalStructureError):
            storage.read_structure(self.root / 'custom.json')
        self.repo.read.assert_not_called()

    def test_real_link_helpers_preserve_filtering_without_source_file(self):
        for filename in ('web_config.py', 'executar_tudo.py'):
            with self.subTest(filename=filename):
                read = load_function(filename, '_carregar_links_cadastrados_fortigate', self.namespace())
                self.assertEqual(read('RJ'), [{'id': 'l1', 'ativo': True}])
                self.assertEqual(read('UNMAPPED'), [])

    def test_real_index_and_count_helpers_use_sql_without_file(self):
        for filename, name in (('web_config.py', '_carregar_indice_regionais_vpn'),
                               ('executar_tudo.py', '_carregar_indice_regionais'),
                               ('executar_tudo.py', '_contar_total_regionais_cadastradas')):
            with self.subTest(name=name):
                read = load_function(filename, name, self.namespace())
                result = read()
                if name.startswith('_contar'):
                    self.assertEqual(result, 1)
                else:
                    self.assertEqual(result[0]['chave'], 'REG_RIO_DE_JANEIRO')

    def test_sql_failures_escape_real_helper_fallbacks(self):
        self.repo.read.side_effect = RegionalStructureError()
        for filename, name, args in (
            ('web_config.py', '_carregar_indice_regionais_vpn', ()),
            ('executar_tudo.py', '_carregar_indice_regionais', ()),
            ('executar_tudo.py', '_contar_total_regionais_cadastradas', ()),
            ('web_config.py', '_carregar_links_cadastrados_fortigate', ('RJ',)),
            ('executar_tudo.py', '_carregar_links_cadastrados_fortigate', ('RJ',)),
        ):
            read = load_function(filename, name, self.namespace())
            with self.subTest(name=name), self.assertRaises(RegionalStructureError):
                read(*args)

    def test_legacy_invalid_json_keeps_existing_helper_result(self):
        self.source.write_text('invalid json', encoding='utf-8')
        read = load_function('web_config.py', '_carregar_indice_regionais_vpn', self.namespace())
        with patch.object(storage, 'enabled', return_value=False):
            self.assertEqual(read(), [])

    def test_empty_primary_server_catalog_never_loads_other_legacy_sources(self):
        namespace = self.namespace()
        namespace['_carregar_servidores_da_estrutura'] = Mock(return_value=[])
        namespace['_carregar_servidores_do_txt_legado'] = Mock(side_effect=AssertionError('No fallback'))
        read = load_function('executar_tudo.py', '_carregar_servidores_configurados', namespace)
        self.assertEqual(read(), [])
        namespace['_carregar_servidores_do_txt_legado'].assert_not_called()

    def test_primary_server_failure_is_not_a_legacy_fallback(self):
        namespace = self.namespace()
        namespace['_carregar_servidores_da_estrutura'] = Mock(side_effect=RegionalStructureError())
        read = load_function('executar_tudo.py', '_carregar_servidores_configurados', namespace)
        with self.assertRaises(RegionalStructureError):
            read()

    def test_legacy_missing_catalog_retains_legacy_fallback(self):
        namespace = self.namespace()
        namespace['_carregar_servidores_da_estrutura'] = Mock(return_value=[])
        namespace['_carregar_servidores_do_txt_legado'] = Mock(return_value=[{'nome': 'Synthetic legacy'}])
        read = load_function('executar_tudo.py', '_carregar_servidores_configurados', namespace)
        manager = Mock()
        manager.listar_servidores.return_value = []
        with patch.object(storage, 'enabled', return_value=False), \
                patch.dict(sys.modules, {'gerenciar_servidores': SimpleNamespace(
                    GerenciadorServidores=Mock(return_value=manager))}):
            self.assertEqual(read(), [{'nome': 'Synthetic legacy'}])
        namespace['_carregar_servidores_do_txt_legado'].assert_called_once_with()

    def test_legacy_existing_empty_catalog_does_not_load_other_sources(self):
        self.source.write_text('{"regionais":{}}', encoding='utf-8')
        namespace = self.namespace()
        namespace['_carregar_servidores_da_estrutura'] = Mock(return_value=[])
        namespace['_carregar_servidores_do_txt_legado'] = Mock(side_effect=AssertionError('No fallback'))
        read = load_function('executar_tudo.py', '_carregar_servidores_configurados', namespace)
        with patch.object(storage, 'enabled', return_value=False):
            self.assertEqual(read(), [])
        namespace['_carregar_servidores_do_txt_legado'].assert_not_called()

    def test_server_loader_uses_manager_when_json_was_retired(self):
        payload = deepcopy(self.payload)
        payload['regionais']['REG_RIO_DE_JANEIRO']['servidores'] = [
            {'id': 's1', 'ip': '192.0.2.1', 'usuario': 'synthetic', 'senha': 'SYNTHETIC'}]
        read = load_function('executar_tudo.py', '_carregar_servidores_da_estrutura', self.namespace())
        with patch('gerenciar_regionais.GerenciadorRegionais', return_value=SimpleNamespace(regionais=payload)) as manager:
            result = read()
        manager.assert_called_once_with(str(self.source))
        self.assertEqual(result[0]['ip'], '192.0.2.1')
        self.assertEqual(result[0]['senha'], 'SYNTHETIC')

    def test_dashboard_regional_read_rethrows_sql_errors(self):
        module = ast.parse((ROOT / 'executar_tudo.py').read_text(encoding='utf-8-sig'))
        block = next(node for node in ast.walk(module) if isinstance(node, ast.If)
                     and any(isinstance(child, ast.Assign)
                             and any(isinstance(target, ast.Name) and target.id == 'estrutura_data'
                                     for target in child.targets)
                             for child in ast.walk(node)))
        self.repo.read.side_effect = RegionalStructureError()
        namespace = self.namespace()
        namespace.update(source_available=storage.source_available, read_structure=storage.read_structure,
                         RegionalStructureError=RegionalStructureError, estrutura_path=self.source)
        with self.assertRaises(RegionalStructureError):
            exec(compile(ast.Module(body=[block], type_ignores=[]), 'isolated-dashboard', 'exec'), namespace)


if __name__ == '__main__':
    unittest.main()
