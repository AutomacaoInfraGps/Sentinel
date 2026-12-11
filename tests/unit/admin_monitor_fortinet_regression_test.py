"""Regressão local de baseline, sem importar a aplicação ou consultar equipamentos."""
import ast
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import unittest
from unittest.mock import Mock

from flask import Flask, redirect, request


class FortinetBaselineRegressionTests(unittest.TestCase):
    def setUp(self):
        source = (Path(__file__).resolve().parents[2] / 'web_config.py').read_text(encoding='utf-8-sig')
        names = {'_reconcile_faz_admin_snapshot', 'admin_aprovar_usuario',
                 'admin_remover_baseline', 'admin_definir_baseline'}
        nodes = [node for node in ast.parse(source).body
                 if isinstance(node, ast.FunctionDef) and node.name in names]
        self.assertEqual(names, {node.name for node in nodes})
        for node in nodes:
            if node.name.startswith('admin_'):
                self.assertTrue(any(isinstance(item, ast.Name) and item.id == 'login_required'
                                    for item in node.decorator_list))
            node.decorator_list = []
        self.baseline = {'FGT-SIMULADO': ['admin', 'old.admin']}
        self.invalidate = Mock()
        self.ns = {'datetime': datetime, 'request': request, 'redirect': redirect,
                   'flash': Mock(), 'url_for': lambda *args, **kwargs: '/admin-logins?refresh=1',
                   '_load_admin_baseline': lambda: deepcopy(self.baseline),
                   '_save_admin_baseline': self.save,
                   '_invalidar_cache_dashboard': self.invalidate}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'web_config.py', 'exec'), self.ns)
        self.app = Flask('fortinet-regression')

    def save(self, baseline):
        self.baseline = deepcopy(baseline)

    def test_approval_is_idempotent_and_invalidates_cache(self):
        with self.app.test_request_context(method='POST'):
            for _ in range(2):
                response = self.ns['admin_aprovar_usuario']('FGT-SIMULADO', 'new.admin')
                self.assertEqual(302, response.status_code)
        self.assertEqual(['admin', 'new.admin', 'old.admin'], self.baseline['FGT-SIMULADO'])
        self.invalidate.assert_called_with('admins')

    def test_removal_preserves_other_approved_admins(self):
        with self.app.test_request_context(method='POST'):
            self.assertEqual(302, self.ns['admin_remover_baseline']('FGT-SIMULADO', 'old.admin').status_code)
        self.assertEqual(['admin'], self.baseline['FGT-SIMULADO'])
        self.invalidate.assert_called_once_with('admins')

    def test_define_baseline_deduplicates_and_sorts_accounts(self):
        with self.app.test_request_context(method='POST', data={
            'device_key':'FGT-SIMULADO', 'admins':'z.admin, admin,z.admin, ,a.admin',
        }):
            self.assertEqual(302, self.ns['admin_definir_baseline']().status_code)
        self.assertEqual(['a.admin', 'admin', 'z.admin'], self.baseline['FGT-SIMULADO'])

    def test_failed_query_keeps_previous_confirmed_alert_and_complete_query_reconciles(self):
        reconcile = self.ns['_reconcile_faz_admin_snapshot']
        previous = {'admins':['admin','unexpected.admin'], 'novos':['unexpected.admin'],
                    'removidos':[], 'ultima_coleta_valida':'2026-11-18T12:00:00'}
        unavailable = reconcile({'visibilidade_completa':False}, ['admin'], previous=previous)
        self.assertEqual(['unexpected.admin'], unavailable['novos'])
        self.assertEqual(previous['admins'], unavailable['admins'])
        complete = reconcile({'visibilidade_completa':True, 'admins':['admin']}, ['admin'])
        self.assertEqual([], complete['novos'])
        self.assertEqual([], complete['removidos'])


if __name__ == '__main__':
    unittest.main()
