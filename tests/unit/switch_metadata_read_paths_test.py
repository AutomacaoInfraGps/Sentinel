from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from flask import Flask

from services import switch_metadata_storage as storage
from services.switch_metadata_repository import MetadataSnapshot, SwitchMetadataError
from tests.unit import switch_metadata_storage_test as fixtures
from tests.unit.vpn_manager_only_test import load_function


class SwitchMetadataReadPathsTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.repo = Mock()
        self.repo.read.return_value = MetadataSnapshot(2, {'hostid:17': {
            'modelo': 'New manual', 'modelo_source': 'manual', 'local': 'New room', 'is_core': True}})
        self.enterContext(patch.object(storage, 'enabled', return_value=True))
        self.enterContext(patch.object(storage, 'SwitchMetadataRepository', return_value=self.repo))
        self.record = {'host': 'PRIVATE', 'hostid': '17', 'modelo': 'Stale',
                       'status': 'maintenance', 'em_manutencao': True, 'regional': 'REG'}

    def test_one_sql_read_per_request_and_new_snapshot_next_request(self):
        with self.app.test_request_context('/'):
            for _ in range(3):
                self.assertEqual(storage.project([self.record])[0]['modelo'], 'New manual')
            self.repo.read.assert_called_once()
        self.repo.read.return_value = MetadataSnapshot(3, {'hostid:17': {'modelo': 'Later'}})
        with self.app.test_request_context('/'):
            self.assertEqual(storage.project([self.record])[0]['modelo'], 'Later')
        self.assertEqual(self.repo.read.call_count, 2)

    def test_projection_preserves_monitoring_and_does_not_mutate_source(self):
        original = deepcopy(self.record)
        result = storage.project([self.record])[0]
        self.assertEqual((result['status'], result['em_manutencao']), ('maintenance', True))
        self.assertEqual(self.record, original)
        self.assertTrue(result['is_core'])
        self.assertNotIn('modelo_source', self.record)

    def test_alias_lookup_matches_manager_priority_without_fusing_records(self):
        self.repo.read.return_value = MetadataSnapshot(3, {
            'hostid:17': {'modelo': 'By id'}, 'host:private': {'modelo': 'By name', 'is_core': False}})
        self.assertEqual(storage.project([self.record])[0]['modelo'], 'By id')
        self.assertEqual(storage.project([{'host': 'PRIVATE'}])[0]['modelo'], 'By name')

    def test_empty_batch_does_not_connect_and_errors_never_return_cached_metadata(self):
        self.assertEqual(storage.project([]), [])
        self.repo.read.assert_not_called()
        self.repo.read.side_effect = SwitchMetadataError()
        with self.assertRaises(SwitchMetadataError):
            storage.project([self.record])

    def test_map_overlays_metadata_even_during_maintenance_without_mutating_status(self):
        payload = {'regionais': [{'codigo': 'REG', 'em_manutencao': True,
                                 'switches': [deepcopy(self.record)]}],
                   'unmapped': {'switches': [{'host': 'PRIVATE', 'hostid': '17'}]}}
        reader = Mock()
        function = load_function('_mapa_projetar_switches_leitura', {'switch_reader': reader})
        with self.app.test_request_context('/'):
            self.assertTrue(function(payload, audit_surface='mapa'))
        item = payload['regionais'][0]['switches'][0]
        self.assertEqual(item['modelo'], 'New manual')
        self.assertEqual(item['status'], 'maintenance')
        self.assertTrue(payload['unmapped']['switches'][0]['is_core'])
        reader.project_records.assert_not_called()
        self.repo.read.assert_called_once()

    def test_cached_firmware_target_receives_current_metadata_without_collection(self):
        manager = SimpleNamespace(obter_switch=lambda host: None)
        namespace = {'gerenciador_switches': manager,
                     '_normalizar_host_switch': lambda value: str(value or '').casefold(),
                     '_mapa_ler_json_output': lambda name: {'PRIVATE': deepcopy(self.record)}}
        function = load_function('_resolver_switch_update', namespace)
        result = function('PRIVATE')
        self.assertEqual(result['modelo'], 'New manual')
        self.assertTrue(result['is_core'])

    def test_shared_status_reader_overlays_metadata_on_every_surface_with_one_sql_read(self):
        from services import switch_reader
        with self.app.test_request_context('/'), patch.object(switch_reader, '_batch_snapshot', return_value={}):
            for surface in switch_reader.READ_SURFACES:
                scope = None if surface == 'switches' else 'REG'
                result = switch_reader.project_records([self.record], audit_surface=surface, regional_scope=scope)
                self.assertEqual(result[0]['modelo'], 'New manual')
                self.assertEqual(result[0]['status'], 'maintenance')
                self.assertTrue(result[0]['is_core'])
            self.repo.read.assert_called_once()

    def test_shared_reader_does_not_fall_back_when_metadata_sql_fails(self):
        from services import switch_reader
        self.repo.read.side_effect = SwitchMetadataError()
        with patch.object(switch_reader, '_batch_snapshot', return_value={}), \
                self.assertRaises(SwitchMetadataError):
            switch_reader.project_records([self.record])

    def test_http_error_contract_is_sanitized_and_reports_unavailability_or_conflict(self):
        function = load_function('switch_metadata_unavailable', {'jsonify': lambda value: value})
        for code, status in (('indisponivel', 503), ('nao_inicializado', 503),
                             ('conflito', 409), ('dados_invalidos', 400)):
            with self.subTest(code=code):
                payload, actual = function(SwitchMetadataError(code))
                self.assertEqual(actual, status)
                self.assertFalse(payload['success'])
                self.assertNotIn('PRIVATE', str(payload))


class SwitchMetadataManagerReadTest(unittest.TestCase):
    def setUp(self):
        fixtures.SwitchMetadataManagerSqlTest.setUp(self)

    def test_sql_edit_by_another_manager_is_visible_without_inventory_reload(self):
        second = fixtures.SwitchMetadataManagerSqlTest.second_manager(self)
        host = self.manager.switches[0]['host']
        self.manager.atualizar_metadados(host, modelo='Manual', local='Room', is_core=True)
        self.assertNotEqual(second.switches[0]['modelo'], 'Manual')
        item = second.obter_switch(host)
        self.assertEqual(item['modelo'], 'Manual')
        self.assertTrue(item['is_core'])
        self.assertNotEqual(second.switches[0]['modelo'], 'Manual')

    def test_successful_save_invalidates_request_local_metadata_snapshot(self):
        host = self.manager.switches[0]['host']
        with Flask(__name__).test_request_context('/'):
            self.assertFalse(self.manager.obter_switch(host)['is_core'])
            self.manager.atualizar_metadados(host, modelo='Current', is_core=True)
            self.assertTrue(self.manager.obter_switch(host)['is_core'])
            self.assertEqual(self.manager.obter_switch(host)['modelo'], 'Current')


if __name__ == '__main__':
    unittest.main()
