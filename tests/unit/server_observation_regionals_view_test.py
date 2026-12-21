"""Exercise the regional route and real template with SQL connectivity enabled."""

import ast
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import time
import unittest
from unittest.mock import Mock, patch

from flask import Flask, current_app, render_template, jsonify
from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader

from services import server_connectivity as connectivity
from services import server_observation_storage as storage
from services import switch_observation_storage as switch_storage, switch_reader
from services.switch_observation_repository import ObservationSnapshot as SwitchSnapshot, SwitchObservationError
from services.regional_structure_repository import RegionalStructureError
from services.server_observation_repository import ObservationSnapshot, ServerObservationError, _name
from tests.unit.server_observation_repository_test import sample


ROOT = Path(__file__).resolve().parents[2]


def functions(names, namespace):
    from services.vpn_observation_repository import VPNObservationError
    from services.unifi_observation_repository import UniFiObservationError
    namespace.setdefault('VPNObservationError', VPNObservationError)
    namespace.setdefault('UniFiObservationError', UniFiObservationError)
    tree = ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8'))
    selected = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    for node in selected:
        node.decorator_list = []
    exec(compile(ast.Module(selected, type_ignores=[]), 'web_config.py', 'exec'), namespace)
    return namespace


class ServerObservationRegionalsViewTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.jinja_loader = ChoiceLoader([
            DictLoader({'base.html': '{% block content %}{% endblock %}'}),
            FileSystemLoader(ROOT / 'templates')])
        self.app.jinja_env.globals['url_for'] = lambda *args, **kwargs: '/synthetic'
        self.app.jinja_env.globals['csrf_token'] = lambda: ''
        self.app.jinja_env.tests['maintenance'] = lambda value: value == 'maintenance'
        self.catalog, self.raw, self.targets = {}, {}, []
        number = 0
        for index in range(52):
            code = 'REG_TEST_' + str(index)
            records = []
            for _ in range(3 if index < 15 else 2 if index < 31 else 0):
                number += 1
                server = {'id': 'S_' + str(number), 'nome': 'Servidor ' + str(number),
                          'ip': '192.0.2.' + str(number), 'status': 'offline',
                          'senha': {'credential_ref': 'PRIVATE_SECRET'}}
                records.append(server)
                self.targets.append((code, server['id'], server['ip']))
                self.raw[_name(server['ip'])] = sample(online=number % 11 != 0)
            self.catalog[code] = {'nome': 'Regional ' + str(index), 'servidores': records}
        repo = Mock()
        repo.read_bound.return_value = (ObservationSnapshot(617, self.raw), 12, self.targets)
        self.repo = repo
        self.enterContext(patch.object(storage, 'enabled', return_value=True))
        self.enterContext(patch.object(storage, 'ServerObservationRepository', return_value=repo))
        self.enterContext(patch('services.server_catalog_reader.project_record', side_effect=lambda value, **kwargs: value))
        self.flash = Mock()
        self.namespace = {
            'time': time, 'datetime': datetime, 'current_app': current_app,
            'server_connectivity': connectivity, 'RegionalStructureError': RegionalStructureError,
            'SwitchObservationError': SwitchObservationError, 'ServerObservationError': ServerObservationError,
            '_display_regional_catalog': lambda: self.catalog,
            '_current_user_groups': lambda: ['synthetic'],
            'access_scope': lambda *args: {'allowed': set(self.catalog)},
            'normalize_regional_code': lambda code: code,
            'load_operational_state': lambda: {},
            '_agrupar_firewalls_regionais_cache': lambda *args, **kwargs: {},
            '_agrupar_vpns_por_regional': lambda *args: {},
            'fortimanager_vpn_reader': Mock(project_records=Mock(return_value=[])),
            '_fresh_operational_records': lambda *args, **kwargs: [],
            '_agrupar_switches_operacionais_atuais': lambda **kwargs: {},
            '_obter_switches_detalhe_regional': lambda *args, **kwargs: (None, []),
            'load_data': lambda *args: {}, '_filtrar_antenas_unifi_ocultas': lambda value: value,
            '_agrupar_antenas_unifi_por_regional': lambda *args: {},
            '_obter_regionais_com_firewall_a_vencer': lambda: {},
            '_obter_links_internet_exibicao': lambda value: [],
            '_preparar_link_para_template': lambda value: value,
            '_regional_metadata_leitura_sql': lambda value, **kwargs: value,
            '_maintenance_for_display': lambda group: {},
            '_mapa_aplicar_manutencoes_regionais': lambda *args: None,
            'render_template': render_template, 'flash': self.flash}
        functions({'listar_regionais', '_servidor_para_exibicao'}, self.namespace)

    def test_route_renders_all_52_regions_and_77_servers_with_real_primary_projection_and_template(self):
        before = deepcopy(self.catalog)
        with self.app.test_request_context('/regionais'):
            html = self.namespace['listar_regionais']()
        self.flash.assert_not_called()
        self.assertIn('52 regionais cadastradas', html)
        self.assertEqual(html.count('id="card-regional-REG_TEST_'), 52)
        self.assertIn('Servidor 77', html)
        self.assertNotIn('PRIVATE_SECRET', html)
        self.assertEqual(self.catalog, before)
        self.repo.read_bound.assert_called_once()

    def test_regional_cards_select_current_sql_switches_instead_of_stale_operational_ids_and_aliases(self):
        raw, bindings = {}, {}
        for number in range(1, 174):
            name = 'SQL_SWITCH_' + str(number)
            raw[name] = {'hostid': str(number), 'regional': 'OLD_LABEL', 'status': 'online',
                         'ip': '198.51.100.' + str(number), 'ultima_verificacao': sample()['tentativa_em']}
            bindings[('zabbix', str(number))] = 'REG_TEST_' + str(number % 52)
        repo = Mock()
        repo.read_projection.return_value = (SwitchSnapshot(351, raw), bindings)
        self.namespace['switch_reader'] = switch_reader
        def fresh(group, *args, **kwargs):
            if group == 'switches':
                raise AssertionError('No stale inventory')
            return []
        self.namespace['_fresh_operational_records'] = Mock(side_effect=fresh)
        self.namespace['_resolver_regional_switches'] = Mock(side_effect=AssertionError('No label guessing'))
        functions({'_agrupar_switches_operacionais_atuais', '_obter_switches_detalhe_regional',
                   '_formatar_ultima_verificacao_switch'}, self.namespace)
        before = deepcopy(raw)
        with patch.object(switch_storage, 'enabled', return_value=True), \
                patch.object(switch_storage, 'SwitchObservationRepository', return_value=repo), \
                patch('services.switch_metadata_storage.project', side_effect=lambda rows: deepcopy(rows)), \
                self.app.test_request_context('/regionais'):
            with self.assertRaises(SwitchObservationError):
                switch_reader.project_records([{'host': 'STALE', 'hostid': '999999'}],
                    audit_surface='regionais', regional_scope='REG_TEST_1')
            html = self.namespace['listar_regionais']()
        self.flash.assert_not_called()
        self.assertIn('52 regionais cadastradas', html)
        self.assertIn('SQL_SWITCH_', html)
        self.assertNotIn('STALE', html)
        import re
        self.assertEqual(sum(map(int, re.findall(r'data-total-switches="(\d+)"', html))), 173)
        self.assertTrue(all(call.args[0] != 'switches' for call in self.namespace['_fresh_operational_records'].call_args_list))
        self.namespace['_resolver_regional_switches'].assert_not_called()
        repo.read_projection.assert_called_once()
        self.assertEqual(raw, before)

    def test_real_switch_sql_failure_is_not_rendered_as_zero_regionals(self):
        self.namespace['_agrupar_switches_operacionais_atuais'] = Mock(side_effect=SwitchObservationError('conflito'))
        self.namespace['jsonify'] = jsonify
        functions({'switch_observation_unavailable'}, self.namespace)
        self.app.register_error_handler(SwitchObservationError, self.namespace['switch_observation_unavailable'])
        self.app.add_url_rule('/regionais', view_func=self.namespace['listar_regionais'])
        response = self.app.test_client().get('/regionais')
        self.assertEqual(response.status_code, 409)
        self.assertFalse(response.get_json()['success'])
        self.assertNotIn('0 regionais cadastradas', response.get_data(as_text=True))
        self.flash.assert_not_called()

    def test_sql_switch_grouping_excludes_unbound_and_unrequested_regions(self):
        rows = {'CURRENT': {'hostid': '1', 'regional': 'OLD'},
                'DENIED': {'hostid': '2', 'regional': 'OLD'}, 'UNBOUND': {'hostid': '3'}}
        bindings = {('zabbix', '1'): 'REG_TEST_0', ('zabbix', '2'): 'REG_DENIED', ('zabbix', '3'): None}
        with patch.object(switch_storage, 'read_projection', return_value=(SwitchSnapshot(1, rows), bindings)):
            grouped = switch_reader.primary_regional_groups(['REG_TEST_0'])
        self.assertEqual(list(grouped), ['REG_TEST_0'])
        self.assertEqual([row['host'] for row in grouped['REG_TEST_0']], ['CURRENT'])
        self.assertEqual(grouped['REG_TEST_0'][0]['regional'], 'REG_TEST_0')
