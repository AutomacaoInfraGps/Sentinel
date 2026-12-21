import ast
from pathlib import Path
import types
import unittest
from unittest.mock import Mock

from flask import Flask, jsonify, request
from services.regional_access_repository import RegionalAccessError

ROOT = Path(__file__).resolve().parents[2]


class RegionalAccessHttpTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.change = Mock(return_value={'group':'GGS_SUPORTE_TEST', 'regional':'REG_A'})
        self.flash = Mock()
        self.authorized = Mock(return_value=True)
        ns = {'app': self.app, 'login_required': lambda f:f, 'request': request,
              '_current_user_groups': lambda:['DOMAIN ADMINS'], 'can_manage_regional_access': self.authorized,
              '_available_regional_codes': lambda:['REG_A'], 'normalize_regional_code': lambda x:str(x or '').upper(),
              'current_user': types.SimpleNamespace(get_id=lambda:'signed-in-author',display_name='display'),
              'change_group_mapping': self.change, 'flash':self.flash, 'url_for':lambda *args:'/permissoes-regionais',
              'redirect': lambda path:('',302), 'render_template':lambda *args,**kwargs:'forbidden',
              'jsonify':jsonify, 'RegionalAccessError': RegionalAccessError}
        tree = ast.parse((ROOT/'web_config.py').read_text(encoding='utf-8'))
        nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and
                 n.name in {'permissoes_regionais', 'regional_access_unavailable'}]
        exec(compile(ast.Module(body=nodes,type_ignores=[]), '<permission-http>', 'exec'), ns)
        self.client = self.app.test_client()

    def test_http_submits_binding_and_signed_in_actor_in_single_call(self):
        result = self.client.post('/permissoes-regionais', data={
            'action':'update', 'group':'GGS_SUPORTE_TEST','old_regional':'REG_OLD','regional':'REG_A'})
        self.assertEqual(result.status_code, 302)
        self.change.assert_called_once_with('update','GGS_SUPORTE_TEST',actor='signed-in-author',
            regional='REG_A', old_regional='REG_OLD', source_ip='127.0.0.1', actor_display='display')
        self.assertEqual(self.flash.call_args.args[1], 'success')

    def test_unauthorized_user_cannot_reach_change_operation(self):
        self.authorized.return_value = False
        result = self.client.post('/permissoes-regionais', data={'regional':'REG_A'})
        self.assertEqual(result.status_code, 403)
        self.change.assert_not_called()

    def test_conflict_does_not_flash_success_or_claim_change(self):
        self.change.side_effect = RegionalAccessError('conflito')
        result = self.client.post('/permissoes-regionais', data={'regional':'REG_A'})
        self.assertEqual(result.status_code, 409)
        self.assertEqual(result.json['code'], 'conflito')
        self.flash.assert_not_called()

    def test_sql_unavailable_returns_503_without_local_fallback(self):
        self.change.side_effect = RegionalAccessError()
        result = self.client.post('/permissoes-regionais', data={'regional':'REG_A'})
        self.assertEqual(result.status_code, 503)
        self.assertIn('Sem fallback local', result.json['message'])
        self.flash.assert_not_called()


if __name__ == '__main__':
    unittest.main()
