"""Real cached map path with native VPN and switch SQL backends active together."""
from copy import deepcopy
import json
import types
import unittest
from unittest.mock import Mock, patch

from flask import Flask, jsonify
from services import switch_observation_storage as storage, switch_reader
from services import vpn_observation_storage as vpn_storage
from services.switch_observation_repository import ObservationSnapshot, SwitchObservationError
from tests.unit import switch_map_reader_test as map_tests
from tests.unit.vpn_observation_source_test import group, record
from tests.unit.vpn_manager_only_test import load_function


class SwitchMapPrimarySourceTest(unittest.TestCase):
    def setUp(self):
        self.fixture = map_tests.SwitchMapReaderTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.enterContext(patch.object(storage, 'enabled', return_value=True))
        self.enterContext(patch.object(vpn_storage, 'enabled', return_value=True))
        self.enterContext(patch.object(vpn_storage, 'primary_records', return_value=group([
            record(tunel='SQL_VPN', regional='REG_TLSV_POA')])['records']))
        self.enterContext(patch('services.switch_metadata_storage.project', side_effect=deepcopy))
        self.raw = {'CURRENT': {'hostid': '1', 'regional': 'OLD_LABEL', 'ip': '192.0.2.1',
            'status': 'online', 'ultima_verificacao': '2026-12-16T15:54:46'},
            'DENIED': {'hostid': '2', 'regional': 'OLD_LABEL', 'status': 'offline'},
            'UNBOUND': {'hostid': '3', 'regional': 'OLD_LABEL', 'status': 'online'}}
        self.bindings = {('zabbix', '1'): 'REG_TLSV_POA', ('zabbix', '2'): 'REG_OTHER', ('zabbix', '3'): None}
        self.read = self.enterContext(patch.object(storage, 'read_projection', return_value=(
            ObservationSnapshot(351, self.raw), self.bindings)))
        self.payload = self.fixture.payload([{'hostid': '99999', 'nome': 'STALE_SWITCH',
            'regional': 'REG_TLSV_POA', 'ip': '192.0.2.99', 'status': 'offline'}])

    def test_cached_map_uses_current_sql_inventory_not_stale_ids_or_old_labels(self):
        before = deepcopy(self.payload)
        result = self.fixture.project(self.payload)
        self.assertEqual(self.payload, before)
        records = result['regionais'][0]['switches']
        self.assertEqual([row['hostid'] for row in records], ['1'])
        self.assertEqual(records[0]['regional'], 'REG_TLSV_POA')
        self.assertEqual(records[0]['nome'], 'CURRENT')
        self.assertEqual(result['regionais'][0]['totais']['switches_online'], 1)
        self.assertEqual(result['regionais'][0]['vpns'][0]['tunel'], 'SQL_VPN')
        self.assertNotIn('STALE_SWITCH', json.dumps(result))
        self.assertNotIn('DENIED', json.dumps(result))
        self.assertEqual([row['hostid'] for row in result['unmapped']['switches']], ['3'])
        self.read.assert_called_once()

    def test_actual_api_returns_200_with_old_cache_and_both_sql_backends(self):
        app = Flask(__name__)
        collect = Mock(side_effect=AssertionError('No synchronous collection'))
        route = load_function('api_mapa_dados', {
            'request': types.SimpleNamespace(args={}), 'jsonify': jsonify,
            '_mapa_carregar_cache': lambda: (deepcopy(self.payload), 1),
            '_mapa_cache_esta_fresco': lambda age: True,
            '_mapa_sincronizar_manutencoes_payload': Mock(),
            '_mapa_filtrar_payload_leitura': self.fixture.project,
            '_mapa_atualizar_fontes_operacionais': collect})
        app.add_url_rule('/api/mapa/dados', view_func=route)
        handler = load_function('switch_observation_unavailable', {'jsonify': jsonify})
        app.register_error_handler(SwitchObservationError, handler)
        response = app.test_client().get('/api/mapa/dados')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['regionais'][0]['switches'][0]['hostid'], '1')
        collect.assert_not_called()

    def test_actual_sql_conflict_is_preserved_without_returning_stale_inventory(self):
        self.read.side_effect = SwitchObservationError('conflito')
        with self.assertRaises(SwitchObservationError):
            self.fixture.project(self.payload)
        self.assertEqual(self.payload['regionais'][0]['switches'][0]['hostid'], '99999')

    def test_moved_switch_is_not_kept_in_old_regional_or_exposed_as_unbound(self):
        self.bindings[('zabbix', '1')] = 'REG_OTHER'
        result = self.fixture.project(self.payload)
        self.assertEqual(result['regionais'][0]['switches'], [])
        self.assertNotIn('CURRENT', json.dumps(result))
        self.assertEqual([row['hostid'] for row in result['unmapped']['switches']], ['3'])

    def test_current_maintenance_overlay_is_preserved_only_for_same_identity_and_binding(self):
        self.payload['regionais'][0]['switches'] = [{'hostid': '1', 'nome': 'OLD_DISPLAY',
            'regional': 'REG_TLSV_POA', 'em_manutencao': True, 'status': 'maintenance'}]
        result = self.fixture.project(self.payload)
        row = result['regionais'][0]['switches'][0]
        self.assertEqual(row['nome'], 'CURRENT')
        self.assertEqual(row['status'], 'maintenance')
        self.assertTrue(row['em_manutencao'])
        self.fixture.scope = {'allowed': {'REG_OTHER'}, 'corporate': False, 'full_view': False}
        denied = self.fixture.project(self.payload)
        self.assertEqual(denied['regionais'], [])
        self.assertEqual(denied['unmapped']['switches'], [])


if __name__ == '__main__':
    unittest.main()
