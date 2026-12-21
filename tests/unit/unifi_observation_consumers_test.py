"""Actual producer and cached map paths, with transport and SQL I/O isolated."""
import ast
from contextlib import redirect_stdout
from copy import deepcopy
import importlib.util
import io
from io import BytesIO
import json
from pathlib import Path
import sys
import types
from unittest.mock import Mock, patch

from flask import Flask, jsonify
from openpyxl import load_workbook
from fluxo_neural import build_neural_export_rows, build_neural_xlsx
from services import unifi_observation_storage as storage
from services.unifi_observation_repository import UniFiObservationError
from tests.unit import unifi_observation_storage_test as storage_tests
from tests.unit import switch_map_primary_source_test as map_tests
from tests.unit.vpn_manager_only_test import load_function

ROOT = Path(__file__).resolve().parents[2]


class UniFiObservationConsumersTest(storage_tests.UniFiObservationStorageTest):
    def data_store(self):
        spec = importlib.util.spec_from_file_location('_unifi_test_data_store', ROOT / 'data_store.py')
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, config=types.SimpleNamespace(PROJECT_ROOT=self.root)):
            spec.loader.exec_module(module)
        self.enterContext(patch.object(storage, 'SOURCE_PATH', module.DATA_DIR / 'unifi.json'))
        return module

    def test_data_store_primary_save_and_read_do_not_touch_json_or_old_publishers(self):
        self.enable()
        module = self.data_store()
        with patch.object(module.tempfile, 'mkstemp', side_effect=AssertionError('No JSON write')), \
             patch('services.operational_ap_postgres.publish_ap_catalog') as old_ap, \
             patch('services.operational_wlan_postgres.publish_wlan_catalog') as old_wlan:
            self.assertTrue(module.save_data('unifi', deepcopy(self.payload), publication=storage.begin()))
            self.assertEqual(module.load_data('unifi'), self.payload)
            old_ap.assert_not_called()
            old_wlan.assert_not_called()
        self.assertFalse(storage.SOURCE_PATH.exists())
        self.repo.save.side_effect = UniFiObservationError('conflito')
        with self.assertRaises(UniFiObservationError):
            module.save_data('unifi', deepcopy(self.payload), publication=storage.begin())
        self.assertFalse(storage.SOURCE_PATH.exists())

    def test_actual_collector_reads_revision_before_transport_and_publishes_with_that_token(self):
        self.enable()
        module = self.data_store()
        events = []
        self.repo.read.side_effect = lambda: (events.append('revision') or
            self.repo.read_projection.return_value[0])
        self.repo.save.side_effect = lambda payload, **kw: events.append(('save', kw['expected_revision']))
        def response(data):
            result = Mock(status_code=200, text='ok')
            result.json.return_value = {'meta': {'rc': 'ok'}, 'data': data}
            return result
        device = {'type': 'uap', 'state': 1, 'name': 'PRIVATE_AP', 'mac': '02:00:00:00:00:01',
                  'ip': '192.0.2.3', 'model': 'U6_TEST', 'radio_table': [], 'radio_table_stats': []}
        def get(url, **kwargs):
            events.append('get')
            if url.endswith('/api/self/sites'):
                return response([{'name': 'site_1', 'desc': 'PRIVATE_SITE'}])
            if url.endswith('/stat/device'):
                return response([device])
            if url.endswith('/rest/wlanconf'):
                return response([{'_id': 'wlan_1', 'name': 'PRIVATE_SSID', 'enabled': True}])
            return response([])
        session = Mock()
        session.get.side_effect = get
        session.post.side_effect = lambda *args, **kw: (events.append('post') or response([]))
        config = types.SimpleNamespace(UNIFI_CONFIG={'host': '192.0.2.15', 'port': 8443,
            'username': 'PRIVATE', 'password': 'PRIVATE'}, UNIFI_HTML=self.root / 'unifi.html',
            ensure_directories=lambda: None)
        with patch.dict(sys.modules, config=config, data_store=module), \
             patch('requests.Session', return_value=session), redirect_stdout(io.StringIO()):
            exec(compile((ROOT / 'Unifi.Py').read_text(encoding='utf-8-sig'), 'Unifi.Py', 'exec'),
                 {'__file__': str(ROOT / 'Unifi.Py')})
        self.assertEqual(events[0], 'revision')
        self.assertIn(('save', 12), events)
        self.assertFalse(storage.SOURCE_PATH.exists())
        published = self.repo.save.call_args.args[0]
        self.assertEqual(published['aps'][0]['site_id'], 'site_1')
        self.assertEqual(published['sites'][0]['wlans_configuradas'][0]['wlan_id'], 'wlan_1')
        self.assertNotIn('password', json.dumps(published))

    def map_fixture(self):
        fixture = map_tests.SwitchMapPrimarySourceTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        load_function('_mapa_projetar_antenas_leitura', fixture.fixture.namespace)
        self.repo.read_projection.return_value[1]['site_1'] = 'REG_TLSV_POA'
        fixture.payload['regionais'][0]['aps'] = [{'mac': '02:00:00:00:00:99',
            'nome': 'STALE_AP', 'site_id': 'site_1', 'status': 'offline'}]
        return fixture

    def test_cached_map_with_unifi_switch_and_vpn_sql_uses_current_membership_and_scope(self):
        self.enable()
        fixture = self.map_fixture()
        before = deepcopy(fixture.payload)
        app = Flask(__name__)
        with app.test_request_context():
            result = fixture.fixture.project(fixture.payload)
        self.assertEqual(fixture.payload, before)
        regional = result['regionais'][0]
        self.assertEqual(regional['aps'][0]['mac'], self.payload['aps'][0]['mac'])
        self.assertEqual(regional['switches'][0]['hostid'], '1')
        self.assertEqual(regional['vpns'][0]['tunel'], 'SQL_VPN')
        self.assertNotIn('STALE_AP', json.dumps(result))
        self.repo.read_projection.assert_called_once()
        fixture.fixture.scope = {'allowed': {'REG_OTHER'}, 'corporate': False, 'full_view': False}
        with app.test_request_context():
            denied = fixture.fixture.project(fixture.payload)
        self.assertEqual(denied['regionais'], [])
        self.assertNotIn('PRIVATE_AP', json.dumps(denied))

    def test_actual_map_api_returns_typed_error_instead_of_empty_inventory(self):
        self.enable()
        fixture = self.map_fixture()
        self.repo.read_projection.side_effect = UniFiObservationError('conflito')
        app = Flask(__name__)
        route = load_function('api_mapa_dados', {'request': types.SimpleNamespace(args={}), 'jsonify': jsonify,
            '_mapa_carregar_cache': lambda: (deepcopy(fixture.payload), 1),
            '_mapa_cache_esta_fresco': lambda age: True,
            '_mapa_sincronizar_manutencoes_payload': Mock(),
            '_mapa_filtrar_payload_leitura': fixture.fixture.project})
        app.add_url_rule('/api/mapa/dados', view_func=route)
        app.register_error_handler(UniFiObservationError,
            load_function('unifi_observation_unavailable', {'jsonify': jsonify}))
        response = app.test_client().get('/api/mapa/dados')
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()['code'], 'conflito')
        self.assertNotIn('regionais', response.get_json())

    def test_page_validators_propagate_primary_failure(self):
        self.enable()
        fixture = self.map_fixture()
        namespace = {'_mapa_encontrar_regional_unifi': lambda *args: 'REG_TLSV_POA'}
        project = load_function('_projetar_antenas_pagina', namespace)
        with patch('services.wlan_reader.validate_catalog', side_effect=UniFiObservationError('conflito')):
            with self.assertRaises(UniFiObservationError):
                project(self.payload, {'REG_TLSV_POA': {}})

    def test_actual_antennas_route_does_not_reinsert_unauthorized_aps(self):
        self.enable()
        namespace = {'load_data': lambda name: deepcopy(self.payload),
            '_filtrar_antenas_unifi_ocultas': deepcopy,
            '_display_regional_catalog': lambda: {'REG_PRIVATE': {}},
            '_current_access_scope': lambda: {'allowed': set()},
            'normalize_regional_code': lambda code: code,
            'render_template': lambda name, **values: values}
        for name in ('_mapa_encontrar_regional_unifi', '_filtrar_unifi_por_escopo_regional',
                     '_projetar_antenas_pagina', 'antenas_unifi'):
            load_function(name, namespace)
        with Flask(__name__).test_request_context('/antenas'):
            result = namespace['antenas_unifi']()
        self.assertEqual(result['unifi_data']['aps'], [])
        self.assertEqual(result['unifi_data']['sites'], [])
        self.assertEqual(result['sites_agrupados'], [])

    def test_neural_and_export_use_current_sql_aps_and_preserve_maintenance(self):
        self.enable()
        fixture = self.map_fixture()
        overlay = deepcopy(self.payload['aps'][0])
        overlay.update(em_manutencao=True, status='maintenance')
        fixture.payload['regionais'][0]['aps'] = [overlay]
        with Flask(__name__).test_request_context():
            result = fixture.fixture.project(fixture.payload)
        self.assertTrue(result['regionais'][0]['aps'][0]['em_manutencao'])
        for surface in ('fluxo_neural', 'exportacao_fluxo_neural'):
            with Flask(__name__).test_request_context():
                payload = fixture.fixture.neural_payload(surface)
            rows = build_neural_export_rows(payload, device_type='aps')
            workbook = load_workbook(BytesIO(build_neural_xlsx(rows)))
            self.assertEqual(workbook.active.max_row, 2)
            self.assertNotIn('STALE_AP', repr(rows))
            workbook.close()

    def test_regionals_real_template_keeps_inventory_and_primary_failure_is_http_error(self):
        from tests.unit import server_observation_regionals_view_test as regional_tests
        self.enable()
        fixture = regional_tests.ServerObservationRegionalsViewTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.repo.read_projection.return_value[1]['site_1'] = 'REG_TEST_1'
        from services.unifi_models import normalizar_modelo_ap
        fixture.namespace['normalizar_modelo_ap'] = normalizar_modelo_ap
        fixture.namespace['load_data'] = lambda name: deepcopy(self.payload)
        regional_tests.functions({'_agrupar_antenas_unifi_por_regional', '_mapa_encontrar_regional_unifi',
                                 '_projetar_antenas_pagina', '_mapa_status'}, fixture.namespace)
        with fixture.app.test_request_context('/regionais'):
            html = fixture.namespace['listar_regionais']()
        self.assertIn('52 regionais cadastradas', html)
        self.assertTrue('PRIVATE_AP' in html, 'SQL AP must remain visible in regional cards')
        fixture.flash.assert_not_called()
        self.repo.read_projection.side_effect = UniFiObservationError('conflito')
        fixture.namespace['jsonify'] = jsonify
        regional_tests.functions({'unifi_observation_unavailable'}, fixture.namespace)
        fixture.app.register_error_handler(UniFiObservationError, fixture.namespace['unifi_observation_unavailable'])
        fixture.app.add_url_rule('/regionais', view_func=fixture.namespace['listar_regionais'])
        response = fixture.app.test_client().get('/regionais')
        self.assertEqual(response.status_code, 409)
        self.assertNotIn('0 regionais cadastradas', response.get_data(as_text=True))

    def test_consolidated_primary_uses_sql_and_refuses_html_on_sql_failure(self):
        self.enable()
        module = self.data_store()
        tree = ast.parse((ROOT / 'executar_tudo.py').read_text(encoding='utf-8-sig'))
        blocks = [node for node in tree.body if isinstance(node, ast.Try) and
            any(isinstance(item, ast.Name) and item.id in ('_unifi_json', 'unifi_json_data')
                for item in ast.walk(node))]
        self.assertEqual(len(blocks), 2)
        namespace = {'unifi_html': 'old HTML', 'aps_regionais_status': {},
            'gerenciador_switches': Mock(), 'is_device_in_maintenance': lambda ap: False,
            'apply_zabbix_maintenance': lambda data, hosts: data,
            '_montar_unifi_html_checklist': lambda aps: 'SQL HTML',
            '_extrair_chave_regional': Mock(side_effect=AssertionError('No alias guessing'))}
        code = compile(ast.Module(blocks, type_ignores=[]), 'executar_tudo.py', 'exec')
        with patch.dict(sys.modules, data_store=module):
            exec(code, namespace)
            self.assertEqual(namespace['aps_online'], 1)
            self.assertEqual(namespace['unifi_html'], 'SQL HTML')
            self.assertEqual(namespace['aps_regionais_status']['REG_PRIVATE']['online'], 1)
            self.repo.read_projection.side_effect = UniFiObservationError('conflito')
            with self.assertRaises(UniFiObservationError):
                exec(code, namespace)
