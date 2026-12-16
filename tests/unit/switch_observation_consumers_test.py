import ast
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from flask import Flask, jsonify
from gerenciar_switches import GerenciadorSwitches
from services import switch_observation_storage as storage, switch_reader
from services import switch_observation_repository as repository
from tests.unit.switch_observation_repository_test import Model
from tests.unit.switch_observation_source_test import sample

ROOT = Path(__file__).resolve().parents[2]


class SwitchObservationConsumersTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=ROOT, prefix='.test-switch-primary-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / 'switches_status_cache.json'
        self.config, self.required = self.root / 'storage.json', self.root / 'required.json'
        for name, value in (('SOURCE_PATH', self.source), ('CONFIG_PATH', self.config), ('REQUIRED_PATH', self.required)):
            self.enterContext(patch.object(storage, name, value))
        self.config.write_text('{"backend":"postgresql"}')
        self.required.write_text('{"version":1}')
        self.enterContext(patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}))
        self.db = Model()
        self.enterContext(patch.object(repository, '_project_normalized'))
        self.repo = repository.SwitchObservationRepository(connection_factory=self.db.connection)
        payload = sample()
        payload['PRIVATE_HOST']['regional'] = 'REG_TEST'
        self.repo.initialize(payload)
        self.enterContext(patch.object(storage, 'SwitchObservationRepository', return_value=self.repo))
        def projected():
            snapshot = self.repo.read()
            return snapshot, {repository.source_identity(name, item): 'REG_TEST' for name, item in snapshot.payload.items()}
        self.enterContext(patch.object(self.repo, 'read_projection', side_effect=projected))
        self.enterContext(patch('services.switch_metadata_storage.project', side_effect=lambda items: deepcopy(items)))
        self.manager = GerenciadorSwitches.__new__(GerenciadorSwitches)
        self.manager.status_cache_file = self.source
        self.manager.auth_token = 'synthetic'
        self.manager.switches, self.manager.regionais = [], {}
        host = {'hostid': '12345', 'name': 'PRIVATE_SWITCH', 'host': 'PRIVATE_SWITCH',
                'status': '0', 'interfaces': [{'ip': '192.0.2.10'}]}
        self.manager._call_api = Mock(side_effect=lambda method, params:
            {'result': [{'groupid': '1', 'name': 'REG_TEST'}]} if method == 'hostgroup.get' else {'result': [host]})
        self.manager._obter_hosts_com_manutencao_direta = Mock(return_value=set())
        self.manager._carregar_problemas_ativos_por_host = Mock(return_value={})
        self.manager._carregar_itens_speed_uplink_por_host = Mock(return_value={})
        self.manager._carregar_metadados = Mock(return_value={})
        self.manager._aplicar_metadados = Mock()
        self.manager._resolver_cores_regionais = Mock()
        self.manager._selecionar_regional_zabbix = Mock(return_value='REG_TEST')
        self.manager._selecionar_interface_principal = Mock(return_value={'ip': '192.0.2.10'})
        self.shadow = self.enterContext(patch('services.operational_switch_postgres.publish_switch_cache'))
        self.app = Flask('switch-primary-test')

    def test_actual_full_collector_publishes_sql_once_without_json_or_old_shadow(self):
        self.source.write_text('invalid legacy source')
        with redirect_stdout(io.StringIO()):
            self.assertTrue(self.manager._carregar_switches_api_unlocked())
        snapshot = self.repo.read()
        self.assertEqual(snapshot.revision, 2)
        self.assertEqual(list(snapshot.payload), ['PRIVATE_SWITCH'])
        self.assertEqual(snapshot.payload['PRIVATE_SWITCH']['status'], 'online')
        self.assertEqual(self.source.read_text(), 'invalid legacy source')
        self.shadow.assert_not_called()

    def test_empty_or_failed_api_preserves_previous_authority_and_memory(self):
        original = self.repo.read()
        self.manager.switches = [{'host': 'PREVIOUS'}]
        for response in ([], RuntimeError('PRIVATE_NETWORK')):
            if isinstance(response, list):
                self.manager._call_api.side_effect = lambda *args: {'result': []}
            else:
                self.manager._call_api.side_effect = response
            with redirect_stdout(io.StringIO()), self.assertRaises(repository.SwitchObservationError):
                self.manager._carregar_switches_api_unlocked()
            self.assertEqual(self.repo.read().payload, original.payload)
            self.assertEqual(self.repo.read().revision, 1)
            self.assertEqual(self.manager.switches, [{'host': 'PREVIOUS'}])

    def test_individual_save_uses_precollection_token_and_never_reuses_it(self):
        publication = storage.begin(self.source)
        switch = dict(self.repo.read().payload['PRIVATE_HOST'], host='PRIVATE_HOST', status='offline')
        self.manager._persistir_status_switch(switch, publication=publication)
        self.assertEqual(self.repo.read().payload['PRIVATE_HOST']['status'], 'offline')
        with self.assertRaises(repository.SwitchObservationError):
            self.manager._persistir_status_switch(switch, publication=publication)
        self.assertFalse(self.source.exists())

    def test_manual_metadata_changes_do_not_republish_old_observation(self):
        self.manager._persistir_status_switch({'host': 'PRIVATE_HOST', 'hostid': '12345', 'modelo': 'Changed'})
        self.assertEqual(self.repo.read().revision, 1)

    def test_full_refresh_conflict_never_overwrites_newer_same_switch_state(self):
        original_call = self.manager._call_api.side_effect
        def concurrent(method, params):
            if method == 'hostgroup.get':
                changed = deepcopy(self.repo.read().payload['PRIVATE_HOST'])
                changed['status'] = 'offline'
                self.repo.publish({'PRIVATE_HOST': changed}, expected_revision=1, full_inventory=False)
            return original_call(method, params)
        self.manager._call_api.side_effect = concurrent
        with redirect_stdout(io.StringIO()), self.assertRaises(repository.SwitchObservationError):
            self.manager._carregar_switches_api_unlocked()
        self.assertEqual(self.repo.read().payload['PRIVATE_HOST']['status'], 'offline')
        self.assertEqual(self.repo.read().revision, 2)

    def test_sql_failure_precedes_real_individual_probe_and_never_falls_back(self):
        self.source.write_text(json.dumps(sample()))
        self.db.row = None
        with self.assertRaises(repository.SwitchObservationError):
            self.manager.verificar_switch('PRIVATE_HOST')
        self.manager._call_api.assert_not_called()
        with self.assertRaises(repository.SwitchObservationError):
            self.manager._carregar_status_cache()

    def test_primary_projection_checks_exact_identity_scope_and_preserves_current_maintenance(self):
        record = {'hostid': '12345', 'regional': 'REG_TEST', 'status': 'online', 'warning_problemas': []}
        result = switch_reader.project_records([record], audit_surface='mapa', regional_scope='REG_TEST')
        self.assertEqual(result[0]['status'], 'warning')
        self.assertEqual(len(result[0]['warning_problemas']), 2)
        with self.assertRaises(repository.SwitchObservationError):
            switch_reader.project_records([record], audit_surface='mapa', regional_scope='DENIED')
        record.update(em_manutencao=True, status='maintenance')
        self.assertEqual(switch_reader.project_records([record])[0]['status'], 'maintenance')
        self.assertFalse(switch_reader.enabled())
        with self.assertRaises(switch_reader.SwitchReadError):
            switch_reader.fetch_snapshot()

    def test_projection_is_read_once_per_request_and_reload_next_request(self):
        record = {'hostid': '12345', 'regional': 'REG_TEST'}
        with self.app.test_request_context('/'):
            for _ in range(4):
                switch_reader.project_records([record])
        self.assertEqual(self.repo.read_projection.call_count, 1)
        with self.app.test_request_context('/'):
            switch_reader.project_records([record])
        self.assertEqual(self.repo.read_projection.call_count, 2)

    def test_invalid_or_partial_flags_and_unversioned_save_are_rejected(self):
        with self.assertRaises(repository.SwitchObservationError):
            self.manager._salvar_status_cache(sample())
        for value in ('invalid', '{"version":2}'):
            self.required.write_text(value)
            with self.assertRaises(repository.SwitchObservationError):
                storage.enabled()
        self.required.unlink()
        with self.assertRaises(repository.SwitchObservationError):
            storage.enabled()

    def test_actual_map_source_reads_sql_and_sql_failure_does_not_become_empty(self):
        tree = ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8-sig'))
        nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                 and node.name in {'_mapa_ler_json_output', 'switch_observation_unavailable'}]
        for node in nodes:
            node.decorator_list = []
        ns = {'PROJECT_ROOT': self.root, 'jsonify': jsonify}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'web_config.py', 'exec'), ns)
        (self.root / 'output').mkdir()
        with patch.object(storage, 'read', return_value=self.repo.read()):
            self.assertEqual(ns['_mapa_ler_json_output']('switches_status_cache.json'), self.repo.read().payload)
        with patch.object(storage, 'read', side_effect=repository.SwitchObservationError()):
            with self.assertRaises(repository.SwitchObservationError):
                ns['_mapa_ler_json_output']('switches_status_cache.json')
        with self.app.test_request_context('/'):
            response, status = ns['switch_observation_unavailable'](repository.SwitchObservationError('conflito'))
        self.assertEqual(status, 409)
        self.assertFalse(response.get_json()['success'])
