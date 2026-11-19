"""Regressões sintéticas dos filtros; não importa a aplicação corporativa."""
import ast
from datetime import datetime
from itertools import product
from pathlib import Path
from types import SimpleNamespace
import unittest

from flask import Flask, render_template
from services.fortinet_monitoring import classify_snapshot


ROOT = Path(__file__).resolve().parents[2]


class FortinetHierarchyTests(unittest.TestCase):
    def test_overlaps_count_each_condition_independently(self):
        devices = {}
        for index, flags in enumerate(product((False, True), repeat=5)):
            alert, offline, unavailable, permission, limited = flags
            devices[str(index)] = dict(novos=['test'] if alert else [], removidos=[],
                offline=offline, consulta_indisponivel=unavailable,
                sem_permissao=permission, monitoramento_limitado=limited)
        source = {'dispositivos': devices, 'total_ok': -1}
        result = classify_snapshot(source)
        self.assertEqual(32, result['total_disp'])
        self.assertEqual([4, 16, 24, 4], [result[k] for k in
            ('total_alertas', 'total_offline', 'total_indisponivel', 'total_ok')])
        self.assertTrue(all('filter_state' not in d for d in devices.values()))
        for key, device in result['dispositivos'].items():
            original = devices[key]
            expected = ('indisponivel' if original['consulta_indisponivel'] or original['sem_permissao']
                else 'alerta' if original['novos'] else 'ok')
            self.assertEqual(expected, device['filter_state'])
            self.assertEqual(original['offline'], 'offline' in device['filter_states'])
            self.assertEqual(original['offline'], device['offline'])
        self.assertEqual(result, classify_snapshot(result))
        self.assertEqual(0, classify_snapshot({})['total_ok'])

    def test_actual_template_hides_unverified_alerts_and_approval_actions(self):
        app = Flask('hierarchy', template_folder=str(ROOT / 'templates'))
        app.jinja_env.globals['url_for'] = lambda *a, **kw: '#'
        devices = {
            'alert': dict(nome='alert', novos=['test'], removidos=[], offline=True),
            'offline': dict(nome='offline', novos=[], removidos=[], offline=True,
                            consulta_indisponivel=True, sem_permissao=True),
            'unavailable': dict(nome='unavailable', novos=[], removidos=[], sem_permissao=True,
                               consulta_indisponivel=True),
            'limited': dict(nome='limited', novos=[], removidos=[], monitoramento_limitado=True),
        }
        for device in devices.values():
            device.update(tipo='fortigate', admins=[])
        with app.test_request_context():
            html = render_template('components/admin_fortinet.html', baseline={},
                                   **classify_snapshot({'dispositivos': devices}))
        for name, state in [('alert', 'alerta offline'), ('offline', 'indisponivel offline'),
                            ('unavailable', 'indisponivel'), ('limited', 'ok')]:
            self.assertIn(f'data-state="{state}" data-nome="{name}"', html)
        alert_section = html.split('data-nome="alert"')[1].split('<!-- /device-card -->')[0]
        self.assertIn('NOVO ADMIN detectado', alert_section)
        self.assertIn('btn-aprovar', alert_section)
        self.assertIn('Offline</span>', alert_section)
        devices['alert']['consulta_valida'] = False
        with app.test_request_context():
            unavailable = render_template('components/admin_fortinet.html', baseline={},
                                        **classify_snapshot({'dispositivos': devices}))
        self.assertNotIn('NOVO ADMIN detectado', unavailable)
        self.assertNotIn('btn-aprovar', unavailable)
        devices['alert']['consulta_valida'] = True
        with app.test_request_context():
            recovered = render_template('components/admin_fortinet.html', baseline={},
                                        **classify_snapshot({'dispositivos': devices}))
        self.assertIn('NOVO ADMIN detectado', recovered)
        self.assertIn('btn-aprovar', recovered)

    def test_failed_fgt_query_clears_current_alerts_until_valid_collection(self):
        tree = ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8-sig'))
        route = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'listar_admin_logins')
        function = next(n for n in ast.walk(route) if isinstance(n, ast.FunctionDef) and n.name == '_consultar_fgt')
        previous = dict(admins=['admin', 'new'], novos=['new'], removidos=['removed'],
                        remocoes_pendentes=['pending'], ultima_coleta_valida='2026-11-19T10:00:00')
        def unavailable(*args):
            raise RuntimeError('Falha simulada')
        namespace = dict(dispositivos_anteriores={'test': previous}, baseline={'test': ['admin']},
            fmg=SimpleNamespace(get_fortigate_admins=unavailable), adom='simulado', cache_anterior={})
        exec(compile(ast.Module(body=[function], type_ignores=[]), 'synthetic-route', 'exec'), namespace)
        _, device, error = namespace['_consultar_fgt']('test')
        self.assertEqual('Falha simulada', error)
        self.assertEqual([], device['novos'])
        self.assertEqual([], device['removidos'])
        self.assertEqual([], device['remocoes_pendentes'])
        self.assertTrue(device['consulta_indisponivel'])
        self.assertEqual('indisponivel', classify_snapshot({'dispositivos': {'test': device}})['dispositivos']['test']['filter_state'])
        namespace['datetime'] = datetime
        namespace['fmg'].get_fortigate_admins = lambda *a: ['admin']
        _, recovered, error = namespace['_consultar_fgt']('test')
        self.assertIsNone(error)
        self.assertEqual([], recovered['novos'])
        self.assertEqual([], recovered['removidos'])
        self.assertTrue(recovered['consulta_valida'])
        self.assertEqual('ok', classify_snapshot({'dispositivos': {'test': recovered}})['dispositivos']['test']['filter_state'])


if __name__ == '__main__':
    unittest.main()
