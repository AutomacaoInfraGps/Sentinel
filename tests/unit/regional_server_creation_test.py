"""Exercise the actual HTTP handler and SQL session with synthetic persistence."""

import ast
from copy import deepcopy
from pathlib import Path
import unittest

from flask import Flask, jsonify, make_response, request
from jinja2 import DictLoader, Environment

from tests.unit import regional_structure_storage_test as storage_test


ROOT = Path(__file__).resolve().parents[2]


class RegionalServerCreationTest(unittest.TestCase):
    manager = storage_test.RegionalStructureStorageTest.manager

    def setUp(self):
        storage_test.RegionalStructureStorageTest.setUp(self)
        self.app = Flask(__name__)
        node = next(n for n in ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8-sig')).body
                    if isinstance(n, ast.FunctionDef) and n.name == 'api_salvar_servidor_regional')
        node.decorator_list = []
        namespace = {'gerenciador_regionais': self.manager(), 'jsonify': jsonify, 'request': request}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'server-creation-handler', 'exec'), namespace)
        self.handler = namespace[node.name]

    def save(self, **changes):
        data = dict(nome='Synthetic new', ip='192.0.2.99', usuario='synthetic', senha='synthetic-new',
                    funcao='DC', sistema_operacional='win_server_25', porta=None)
        data.update(changes)
        with self.app.test_request_context('/api/regional/REG_TESTE/servidor', method='POST', json=data):
            return make_response(self.handler('REG_TESTE'))

    def test_create_after_deletion_does_not_reuse_existing_generated_id(self):
        regional = self.repo.payload['regionais']['REG_TESTE']
        original = deepcopy(regional['servidores'][0])
        regional['servidores'] = [dict(original, id='srv_reg_teste_01'),
                                 dict(original, id='srv_reg_teste_03')]
        response = self.save()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json['success'], response.json)
        servers = self.repo.payload['regionais']['REG_TESTE']['servidores']
        self.assertEqual([s['id'] for s in servers], ['srv_reg_teste_01', 'srv_reg_teste_03', 'srv_reg_teste_04'])
        self.assertEqual(servers[-1]['sistema_operacional'], 'win_server_25')
        self.assertIsNone(servers[-1]['porta'])
        self.assertIn('credential_ref', servers[-1]['senha'])
        self.assertEqual(self.repo.revision, 2)

    def test_edit_keeps_existing_identity_and_password_when_blank(self):
        response = self.save(id='s1', senha='')
        self.assertTrue(response.json['success'], response.json)
        servers = self.repo.payload['regionais']['REG_TESTE']['servidores']
        self.assertEqual(len(servers), 1)
        self.assertEqual(servers[0]['id'], 's1')
        self.assertEqual(self.store.writes, [])

    def test_creation_skips_multiple_collisions_including_case_variations(self):
        regional = self.repo.payload['regionais']['REG_TESTE']
        original = deepcopy(regional['servidores'][0])
        regional['servidores'] = [dict(original, id=identity) for identity in
                                 ('old', 'SRV_REG_TESTE_04', 'srv_reg_teste_05')]
        response = self.save()
        self.assertTrue(response.json['success'], response.json)
        self.assertEqual(self.repo.payload['regionais']['REG_TESTE']['servidores'][-1]['id'], 'srv_reg_teste_06')

    def test_create_without_collision_keeps_existing_id_format(self):
        response = self.save()
        self.assertTrue(response.json['success'], response.json)
        self.assertEqual(self.repo.payload['regionais']['REG_TESTE']['servidores'][-1]['id'], 'srv_reg_teste_02')

    def test_sql_failure_is_not_reported_as_success_and_does_not_write_vault(self):
        self.repo.fail = True
        response = self.save()
        self.assertEqual(response.status_code, 503)
        self.assertFalse(response.json['success'])
        self.assertEqual(self.repo.revision, 1)
        self.assertEqual(self.store.writes, [])

    def test_windows_2025_option_is_available_and_selected_when_editing(self):
        template = (ROOT / 'templates/servidor_regional_form.html').read_text(encoding='utf-8-sig')
        environment = Environment(loader=DictLoader({'form.html': template,
            'base.html': '{% block content %}{% endblock %}{% block scripts %}{% endblock %}'}), autoescape=True)
        environment.globals['url_for'] = lambda *args, **kwargs: '/synthetic'
        for server in (None, {'id': 's1', 'sistema_operacional': 'win_server_25', 'tipo': 'vm'}):
            rendered = environment.get_template('form.html').render(servidor=server,
                regional_codigo='REG_TESTE', regional_nome='Synthetic', acao='Adicionar')
            self.assertIn('value="win_server_25"', rendered)
            if server:
                self.assertIn('value="win_server_25" selected', rendered)


if __name__ == '__main__':
    unittest.main()
