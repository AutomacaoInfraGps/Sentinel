"""Retired routes exercised without importing the real app, credentials or collectors."""
import ast
from pathlib import Path
import unittest
from unittest.mock import MagicMock

from flask import Flask, jsonify, redirect, url_for


ROOT = Path(__file__).resolve().parents[2]


class DirectWanDisabledTests(unittest.TestCase):
    def setUp(self):
        tree = ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8-sig'))
        self.functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        self.manager = MagicMock()
        self.manager.autenticar.side_effect = AssertionError('Direct access forbidden')
        self.app = Flask(__name__)
        self.app.add_url_rule('/links', 'listar_links', lambda: 'Links')
        namespace = dict(jsonify=jsonify, redirect=redirect, url_for=url_for, gerenciador_fortigate=self.manager)
        for name, path in (('wan_status_page', '/wan/status'), ('api_fortigate_wan_status', '/api/fortigate/wan/status')):
            node = self.functions[name]
            self.assertTrue(any(isinstance(decorator, ast.Name) and decorator.id == 'login_required' for decorator in node.decorator_list))
            node.decorator_list = []
            exec(compile(ast.Module(body=[node], type_ignores=[]), 'web_config.py', 'exec'), namespace)
            self.app.add_url_rule(path, name, namespace[name])

    def test_old_bookmark_redirects_to_current_links_without_queries(self):
        response = self.app.test_client().get('/wan/status')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/links')
        self.assertEqual(self.manager.mock_calls, [])

    def test_old_polling_api_returns_gone_not_a_false_offline_status(self):
        for _ in range(3):
            response = self.app.test_client().get('/api/fortigate/wan/status')
            self.assertEqual(response.status_code, 410)
            self.assertFalse(response.json['success'])
            self.assertEqual(response.json['status'], 'direct_fortigate_disabled')
            self.assertEqual(response.json['replacement_url'], '/links')
            self.assertNotIn('offline', response.json)
            self.assertNotIn('wan_interfaces', response.json)
        self.assertEqual(self.manager.mock_calls, [])

    def test_fortimanager_paths_still_available_and_no_default_direct_manager_calls(self):
        tree = ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8-sig'))
        methods = [node.func.attr for node in ast.walk(tree) if isinstance(node, ast.Call)
                   and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                   and node.func.value.id == 'gerenciador_fortigate']
        self.assertEqual(methods, ['obter_vpn_ipsec_fortimanager'])
        self.assertIn('listar_links', self.functions)
        self.assertIn('api_verificar_links', self.functions)
        self.assertIn('api_sincronizar_links_todas_regionais', self.functions)


if __name__ == '__main__':
    unittest.main()
