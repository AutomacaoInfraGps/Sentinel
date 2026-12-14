"""Count real read paths with synthetic data; no timing estimates or production access."""

import ast
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from flask import Flask, g, has_request_context, request

from services import regional_structure_storage as storage
from services.regional_structure_repository import RegionalStructureError, StructureSnapshot
from tests.unit.navigation_performance_test import ROOT
from tests.unit.regional_structure_storage_test import MemoryRepository, sample


class BatchStore:
    def __init__(self, values):
        self.values = dict(values)
        self.get_many = Mock(side_effect=lambda refs: {ref: self.values[ref] for ref in refs})
        self.get = Mock(side_effect=AssertionError('No per-reference vault reads'))
        self.put = Mock(side_effect=AssertionError('No secret writes'))


class RegionalVaultBatchTest(unittest.TestCase):
    def setUp(self):
        self.repo = MemoryRepository()
        self.repo.payload['regionais']['REG_TESTE']['servidores'] = [
            {'id': str(index), 'nome': 'Synthetic', 'senha': {'credential_ref': 'synthetic/' + str(index)}}
            for index in range(76)]
        self.store = BatchStore({'synthetic/' + str(index): 'synthetic-value' for index in range(76)})
        self.session = storage.RegionalStructureSession(store_factory=lambda: self.store, repository=self.repo)

    def test_76_credentials_are_read_in_one_batch_per_load_or_save(self):
        result = self.session.load()
        self.assertEqual(len(result['regionais']['REG_TESTE']['servidores']), 76)
        self.store.get_many.assert_called_once()
        self.assertEqual(len(self.store.get_many.call_args.args[0]), 76)
        self.session.save()
        self.assertEqual(self.store.get_many.call_count, 2)
        self.store.get.assert_not_called()
        self.store.put.assert_not_called()
        self.assertEqual(self.repo.revision, 2)
        self.assertEqual(self.repo.payload['regionais']['REG_TESTE']['servidores'][0]['senha'],
                         {'credential_ref': 'synthetic/0'})

    def test_batch_failure_never_falls_back_to_individual_reads_or_old_secrets(self):
        self.session.load()
        self.store.get_many.side_effect = RuntimeError('PRIVATE VAULT DETAIL')
        with self.assertRaises(RegionalStructureError):
            self.session.load()
        self.store.get.assert_not_called()
        with self.assertRaises(RegionalStructureError):
            self.session.current()

    def test_missing_extra_or_empty_batch_entries_fail_closed(self):
        for result in ({}, {'extra': 'synthetic'}, {'synthetic/0': ''}, None):
            with self.subTest(result_type=type(result).__name__):
                self.store.get_many.side_effect = None
                self.store.get_many.return_value = result
                with self.assertRaises(RegionalStructureError):
                    self.session.load()
        self.store.get.assert_not_called()


class RegionalSqlDisplayPerformanceTest(unittest.TestCase):
    def setUp(self):
        self.payload = sample()
        self.payload['regionais'] = {f'REG_{index}': deepcopy(next(iter(sample()['regionais'].values())))
                                     for index in range(51)}
        self.repo = Mock()
        self.repo.read.side_effect = lambda: StructureSnapshot(1, deepcopy(self.payload))
        self.manager = Mock()
        for method in ('listar_regionais', 'obter_regional', 'recarregar_regionais'):
            getattr(self.manager, method).side_effect = AssertionError('No resolved-manager reload')
        stack = ExitStack()
        self.addCleanup(stack.close)
        for context in (patch.object(storage, 'enabled', return_value=True),
                        patch.object(storage, 'RegionalStructureRepository', return_value=self.repo),
                        patch('core.secret_store.JsonSecretStore', side_effect=AssertionError('No server vault')),
                        patch.object(Path, 'read_bytes', side_effect=AssertionError('No JSON'))):
            stack.enter_context(context)
        tree = ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8-sig'))
        self.tree = tree
        self.namespace = {'gerenciador_regionais': self.manager, 'has_request_context': has_request_context,
                          'request': request, 'g': g}
        nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                 and node.name in {'_display_regional_catalog', '_available_regional_codes'}]
        for node in nodes:
            node.decorator_list = []
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'isolated-display', 'exec'), self.namespace)
        self.app = Flask(__name__)

    def test_scope_and_multiple_display_reads_use_one_sql_snapshot_per_get(self):
        with self.app.test_request_context('/'):
            self.assertEqual(len(self.namespace['_available_regional_codes']()), 51)
            for _ in range(3):
                result = self.namespace['_display_regional_catalog']()
            self.assertIsInstance(result['REG_0']['servidores'][0]['senha'], dict)
        self.repo.read.assert_called_once_with()
        self.payload['regionais']['REG_NEW'] = {'nome': 'New'}
        with self.app.test_request_context('/'):
            self.assertEqual(len(self.namespace['_available_regional_codes']()), 52)
        self.assertEqual(self.repo.read.call_count, 2)

    def test_post_requests_have_no_catalog_memoization(self):
        with self.app.test_request_context('/', method='POST'):
            self.namespace['_display_regional_catalog']()
            self.namespace['_display_regional_catalog']()
        self.assertEqual(self.repo.read.call_count, 2)

    def test_actual_antennas_page_uses_one_sql_read_without_resolving_server_secrets(self):
        node = next(node for node in self.tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == 'antenas_unifi')
        node.decorator_list = []
        source = {'aps': [{'site': 'allowed', 'status': 'online'}]}
        filtered = {'aps': []}
        filter_scope = Mock(return_value=filtered)
        project = Mock(side_effect=lambda data, regions: data)
        self.namespace.update(
            load_data=Mock(return_value=source), _filtrar_antenas_unifi_ocultas=lambda data: data,
            _current_access_scope=lambda: {'allowed': {'REG_0'}},
            normalize_regional_code=lambda code: code,
            _filtrar_unifi_por_escopo_regional=filter_scope,
            _projetar_antenas_pagina=project,
            render_template=lambda template, **values: values,
        )
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'isolated-antennas', 'exec'), self.namespace)
        with self.app.test_request_context('/antenas'):
            self.namespace['_available_regional_codes']()
            result = self.namespace['antenas_unifi']()
        self.repo.read.assert_called_once_with()
        self.manager.obter_regional.assert_not_called()
        self.manager.recarregar_regionais.assert_not_called()
        args = filter_scope.call_args.args
        self.assertEqual(set(args[1]), set(self.payload['regionais']))
        self.assertTrue(args[2]('REG_0'))
        self.assertFalse(args[2]('REG_1'))
        project.assert_called_once_with(filtered, self.payload['regionais'])
        self.assertEqual(result, {'unifi_data': filtered, 'sites_agrupados': []})

    def test_failure_in_a_new_request_never_reuses_previous_request_catalog(self):
        with self.app.test_request_context('/'):
            self.namespace['_display_regional_catalog']()
        self.repo.read.side_effect = RegionalStructureError()
        with self.app.test_request_context('/'), self.assertRaises(RegionalStructureError):
            self.namespace['_display_regional_catalog']()

    def test_actual_switches_setup_uses_catalog_once_instead_of_52_manager_reloads(self):
        node = next(node for node in self.tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == 'listar_switches')
        block = next(item for item in node.body if isinstance(item, ast.Try))
        end = next(index for index, item in enumerate(block.body) if isinstance(item, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == 'regionais_configuradas'
                           for target in item.targets))
        node.decorator_list = []
        node.body = block.body[:end + 1] + [ast.Return(value=ast.Name(id='regionais_configuradas', ctx=ast.Load()))]
        ast.fix_missing_locations(node)
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'isolated-switches-setup', 'exec'), self.namespace)
        with self.app.test_request_context('/switches'):
            result = self.namespace['listar_switches']()
        self.assertEqual(set(result), set(self.payload['regionais']))
        self.repo.read.assert_called_once_with()
        self.manager.obter_regional.assert_not_called()
        self.manager.listar_regionais.assert_not_called()

    def test_collection_setup_reloads_resolved_catalog_only_once_for_all_regions(self):
        self.manager.recarregar_regionais.side_effect = None
        self.manager.recarregar_regionais.return_value = self.payload
        node = next(node for node in self.tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == '_executar_sincronizacao_links_todas_regionais')
        end = next(index for index, item in enumerate(node.body) if isinstance(item, ast.For))
        node.decorator_list = []
        node.body = node.body[:end + 1] + [ast.Return(value=ast.Name(id='regionais_validas', ctx=ast.Load()))]
        ast.fix_missing_locations(node)
        self.namespace.update(has_app_context=lambda: False, app=Mock(),
                              _get_fortimanager_adom=lambda: 'root',
                              _list_fortimanager_devices=lambda adom: [])
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'isolated-collection-setup', 'exec'), self.namespace)
        result = self.namespace['_executar_sincronizacao_links_todas_regionais']()
        self.assertEqual(len(result), 51)
        self.manager.recarregar_regionais.assert_called_once_with()
        self.manager.obter_regional.assert_not_called()


if __name__ == '__main__':
    unittest.main()
