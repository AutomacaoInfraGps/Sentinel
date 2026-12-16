"""Read hooks never alter admin approval endpoints or execute collection on cache hits."""

import ast
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from services import admin_reader as reader
from services.fortinet_monitoring import classify_snapshot
from tests.unit import admin_reader_test as fixtures
from tests.unit.operational_admin_catalog_test import sources
from tests.unit.vpn_manager_only_test import load_function


class AdminViewsReaderTest(unittest.TestCase):
    setUp = fixtures.AdminReaderTest.setUp
    prepare = fixtures.AdminReaderTest.prepare
    load = fixtures.AdminReaderTest.load

    def namespace(self, cache=None):
        values = sources()
        namespace = {'_carregar_cache_dashboard': lambda *args, **kwargs: deepcopy(values[0] if cache is None else cache),
                     '_load_admin_baseline': lambda: deepcopy(values[1]),
                     '_get_fortimanager_adom': lambda: 'test',
                     'request': SimpleNamespace(args={}),
                     'classify_snapshot': classify_snapshot,
                     'render_template': lambda template, **kwargs: kwargs,
                     'FortiManagerClient': MagicMock(side_effect=AssertionError('Collector must not run'))}
        load_function('_admin_leitura_sql', namespace)
        return namespace

    def test_cached_page_uses_confirmed_accounts_and_baseline_without_collection(self):
        self.load()
        namespace = self.namespace()
        page = load_function('listar_admin_logins', namespace)
        with patch.object(reader, 'fetch_snapshot') as fetch:
            result = page()
        self.assertEqual(result['dispositivos'], classify_snapshot(sources()[0])['dispositivos'])
        self.assertEqual(result['baseline'], sources()[1])
        self.assertTrue(result['usando_cache'])
        self.assertEqual(result['admin_eventos'], [])
        namespace['FortiManagerClient'].assert_not_called()
        fetch.assert_not_called()
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['admin_logins']['fontes']['postgresql'], 1)

    def test_optional_reader_error_preserves_cache_and_fresh_approval(self):
        self.load()
        namespace = self.namespace()
        approved = {'FGT_TEST': ['FRESH_APPROVAL_PRIVATE']}
        namespace['_load_admin_baseline'] = lambda: deepcopy(approved)
        page = load_function('listar_admin_logins', namespace)
        with patch.object(reader, 'project_payload', side_effect=RuntimeError('PRIVATE')):
            result = page()
        self.assertEqual(result['baseline'], approved)
        self.assertEqual(result['dispositivos'], classify_snapshot(sources()[0])['dispositivos'])

    def test_ad_entry_preserves_sql_validation_and_classification_without_collection(self):
        self.load()
        namespace = self.namespace()
        namespace['request'].args = {'area': 'ad'}
        page = load_function('listar_admin_logins', namespace)
        with patch.object(reader, 'fetch_snapshot') as fetch:
            result = page()
        self.assertEqual(result['dispositivos'], classify_snapshot(sources()[0])['dispositivos'])
        self.assertEqual(result['baseline'], sources()[1])
        namespace['FortiManagerClient'].assert_not_called()
        fetch.assert_not_called()
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['admin_logins']['fontes']['postgresql'], 1)

    def test_cache_is_classified_after_sql_projection(self):
        namespace = self.namespace()
        projected = sources()[0]
        projected['dispositivos']['__fortimanager__']['consulta_indisponivel'] = True
        namespace['_admin_leitura_sql'] = MagicMock(return_value=(projected, sources()[1]))
        page = load_function('listar_admin_logins', namespace)
        for args in ({}, {'area': 'ad'}):
            with self.subTest(args=args):
                namespace['request'].args = args
                result = page()
                self.assertEqual(result['dispositivos']['__fortimanager__']['filter_state'], 'indisponivel')
                self.assertEqual(result['total_indisponivel'], 1)
        self.assertEqual(namespace['_admin_leitura_sql'].call_count, 2)

    def test_central_notifications_validate_source_without_adding_regional_or_old_accounts(self):
        self.load(observed=[*self.observed, ('__fortimanager__', 'OLD_PRIVATE', 'cache_sem_confirmacao_atual', True)])
        function = load_function('_notification_central_admin_baseline_records', self.namespace())
        self.assertEqual(function(), [])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['notificacoes_centrais']['fontes']['postgresql'], 1)
        payload = sources()[0]
        payload['dispositivos']['__fortimanager__']['novos'] = ['PENDING_PRIVATE']
        function = load_function('_notification_central_admin_baseline_records', self.namespace(payload))
        records = function()
        self.assertEqual(len(records), 1)
        self.assertTrue(records[0]['baseline_pending'])
        self.assertEqual(records[0]['descricao'], '1 novo(s) aguardando aprovacao')
        self.assertNotIn('PRIVATE', str(records))

    def map_source(self):
        tree = ast.parse((reader.ROOT / 'web_config.py').read_text(encoding='utf-8'))
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                        and node.name == '_montar_dados_mapa_monitoramento')
        start = next(index for index, node in enumerate(function.body) if isinstance(node, ast.Assign)
                     and any(isinstance(target, ast.Name) and target.id == 'admins_cache' for target in node.targets))
        body = function.body[start:start + 3]
        self.assertIsInstance(body[-1], ast.For)
        namespace = self.namespace()
        namespace.update(_mapa_ler_json_output=lambda name: deepcopy(sources()[0]),
                         _mapa_encontrar_regional_por_nome=lambda regionals, name: 'REG_TEST')
        node = ast.FunctionDef(name='map_source', args=ast.arguments(posonlyargs=[], args=[ast.arg(arg='regionais')],
                              kwonlyargs=[], kw_defaults=[], defaults=[]),
                               body=[*body, ast.Return(value=ast.Name(id='regionais', ctx=ast.Load()))], decorator_list=[])
        exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), '<map-admin-source>', 'exec'), namespace)
        return namespace['map_source']

    def test_map_native_source_keeps_existing_summary_and_offline_suppression(self):
        self.load()
        function = self.map_source()
        result = function({'REG_TEST': {'admins': [], 'firewalls': []}})
        self.assertEqual(len(result['REG_TEST']['admins']), 1)
        item = result['REG_TEST']['admins'][0]
        self.assertEqual(item['descricao'], '1 admin(s)')
        self.assertEqual(item['status'], 'offline')
        self.assertNotIn('PRIVATE', str(result))
        result = function({'REG_TEST': {'admins': [], 'firewalls': [{'status_disponibilidade': 'offline'}]}})
        self.assertEqual(result['REG_TEST']['admins'][0]['status'], 'online')
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['origem_mapa']['fontes']['postgresql'], 2)

    def test_approval_and_refresh_paths_have_no_sql_projection_and_startup_is_optional(self):
        tree = ast.parse((reader.ROOT / 'web_config.py').read_text(encoding='utf-8'))
        for name in ('admin_aprovar_usuario', 'admin_remover_baseline', 'admin_definir_baseline',
                     'atualizar_cache_seguranca_dashboard', '_save_admin_baseline'):
            function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
            calls = {node.func.id for node in ast.walk(function) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
            self.assertNotIn('_admin_leitura_sql', calls)
        page = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'listar_admin_logins')
        self.assertEqual(sum(isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                             and node.func.id == '_admin_leitura_sql' for node in ast.walk(page)), 2)
        startup = ast.parse((reader.ROOT / 'run_web_service.py').read_text(encoding='utf-8'))
        imports = [node for node in ast.walk(startup) if isinstance(node, ast.ImportFrom) and node.module == 'services.admin_reader']
        self.assertEqual(len(imports), 1)
        self.assertTrue(any(isinstance(node, ast.Try) and imports[0] in node.body for node in ast.walk(startup)))


if __name__ == '__main__':
    unittest.main()
