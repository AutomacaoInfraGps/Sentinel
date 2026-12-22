"""Inventory projection and route contracts without app/secret/network imports."""

import ast
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock

from flask import Flask
from services.server_inventory import build_inventory


ROOT = Path(__file__).resolve().parents[2]


class ServerInventoryTests(unittest.TestCase):
    def setUp(self):
        self.server = {'id': 'same-id', 'nome': 'Server', 'ip': '192.0.2.1',
                       'status': 'offline', 'senha': 'SECRET', 'usuario': 'SECRET',
                       'credential_ref': 'SECRET', 'hardware': {'secret': 'SECRET'}}
        self.catalog = {'regionais': {
            'REG_A': {'nome': 'Alpha', 'servidores': [self.server]},
            'REG_B': {'nome': 'Beta', 'servidores': [dict(self.server, ip='192.0.2.2')]},
        }}

    def test_scope_filter_applies_before_projection(self):
        project = MagicMock(side_effect=lambda item: dict(item, status='online'))
        rows = build_inventory(self.catalog, {'REG_A'}, project)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['regional'], 'REG_A')
        self.assertEqual(rows[0]['status'], 'online')
        project.assert_called_once()

    def test_credentials_unknown_and_hardware_fields_never_leave_projection(self):
        def project(item):
            self.assertNotIn('senha', item)
            return dict(item, password='SECRET', details={'secret': 'SECRET'})
        rows = build_inventory(self.catalog, {'REG_A'}, project)
        self.assertNotIn('SECRET', repr(rows))
        self.assertNotIn('hardware', rows[0])

    def test_identical_ids_in_different_regionals_are_not_merged(self):
        rows = build_inventory(self.catalog, {'REG_A', 'REG_B'}, dict)
        self.assertEqual(len(rows), 2)
        self.assertEqual({row['regional'] for row in rows}, {'REG_A', 'REG_B'})

    def test_projection_does_not_mutate_catalog_and_keeps_zero_response(self):
        before = deepcopy(self.catalog)
        rows = build_inventory(self.catalog, {'REG_A'}, lambda item: dict(item, tempo_resposta=0))
        self.assertEqual(rows[0]['tempo_resposta'], 0)
        self.assertEqual(before, self.catalog)

    def test_maintenance_and_inactive_override_reachable_status(self):
        for fields, expected in (({'em_manutencao': True}, 'maintenance'), ({'ativo': False}, 'inativo')):
            self.server.update(fields)
            rows = build_inventory(self.catalog, {'REG_A'}, lambda item: dict(item, status='online'))
            self.assertEqual(rows[0]['status'], expected)
            for field in fields:
                self.server.pop(field)

    def test_page_and_feed_use_same_scoped_inventory_and_no_remote_probe(self):
        tree = ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8-sig'))
        names = {'servidores', '_inventario_servidores', 'api_inventario_servidores'}
        nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
        for node in nodes:
            node.decorator_list = []
        render = MagicMock()
        reload_catalog = MagicMock(return_value=self.catalog)
        namespace = {'gerenciador_regionais': SimpleNamespace(recarregar_regionais=reload_catalog),
                     '_display_regional_catalog': lambda: reload_catalog()['regionais'],
                     '_current_user_groups': lambda: ('regional',),
                     'can_access_regional': lambda groups, code, available: code == 'REG_A',
                     'server_connectivity': SimpleNamespace(project=dict), 'render_template': render}
        app = Flask(__name__)
        namespace['jsonify'] = app.json.response
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'isolated-inventory', 'exec'), namespace)
        with app.app_context():
            namespace['servidores']()
            response = namespace['api_inventario_servidores']()
        self.assertEqual(render.call_args.args, ('servidores_infra.html',))
        self.assertEqual(render.call_args.kwargs['inventory'], response.get_json()['servidores'])
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertNotIn('SECRET', response.get_data(as_text=True))
        self.assertEqual(reload_catalog.call_count, 2)  # one load per HTML/feed request


if __name__ == '__main__':
    unittest.main()
