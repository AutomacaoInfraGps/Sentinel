import ast
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from flask import Flask
from services import server_connectivity as service
from services import server_observation_storage as storage
from services.server_observation_repository import ObservationSnapshot, ServerObservationError, _name
from tests.unit.server_observation_repository_test import TARGET, SECOND, sample, payload


class ServerObservationStorageTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=storage.ROOT)
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        for field, name in (('CONFIG_PATH', 'config.json'), ('REQUIRED_PATH', 'required.json')):
            p = patch.object(storage, field, self.folder / name)
            p.start()
            self.addCleanup(p.stop)
        p = patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'})
        p.start()
        self.addCleanup(p.stop)

    def configure(self):
        storage.CONFIG_PATH.write_text('{"backend":"postgresql"}', encoding='utf-8')
        storage.REQUIRED_PATH.write_text('{"version":1}', encoding='utf-8')

    def test_only_explicit_complete_valid_pair_enables_primary(self):
        self.assertFalse(storage.enabled())
        self.configure()
        self.assertTrue(storage.enabled())
        for path, content in ((storage.CONFIG_PATH, '{"backend":"postgresql","backend":"postgresql"}'),
                              (storage.REQUIRED_PATH, '{"version":true}'),
                              (storage.CONFIG_PATH, '{"backend":"legacy"}')):
            self.configure()
            path.write_text(content, encoding='utf-8')
            with self.assertRaises(ServerObservationError):
                storage.enabled()
        for missing in (storage.CONFIG_PATH, storage.REQUIRED_PATH):
            self.configure()
            missing.unlink()
            with self.assertRaises(ServerObservationError):
                storage.enabled()
        self.configure()
        for host, mode in (('OTHER', 'production'), ('RIGEL', 'hml')):
            with patch.dict('os.environ', {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}):
                with self.assertRaises(ServerObservationError):
                    storage.enabled()

    def test_lookup_memo_is_per_request_and_never_resolves_another_identity_or_ip(self):
        self.configure()
        repo = Mock()
        repo.read_bound.return_value = (ObservationSnapshot(1, payload()), 9, [TARGET, SECOND])
        with patch.object(storage, 'ServerObservationRepository', return_value=repo), Flask(__name__).test_request_context():
            server = {'id': TARGET[1], 'ip': TARGET[2]}
            first = storage.lookup(server, TARGET[0])
            first['status'] = 'offline'
            self.assertEqual(storage.lookup(server, TARGET[0])['status'], 'online')
            self.assertIsNone(storage.lookup(server, 'OTHER'))
            self.assertIsNone(storage.lookup({'id': 'OTHER', 'ip': TARGET[2]}, TARGET[0]))
            self.assertIsNone(storage.lookup({'id': TARGET[1], 'ip': SECOND[2]}, TARGET[0]))
            repo.read_bound.assert_called_once()
            storage.invalidate()
            storage.lookup(server, TARGET[0])
            self.assertEqual(repo.read_bound.call_count, 2)

    def test_publication_uses_prior_state_catalog_revision_and_is_single_use(self):
        self.configure()
        repo = Mock()
        repo.read_bound.return_value = (ObservationSnapshot(1, payload()), 9, [TARGET, SECOND])
        updated = payload()
        updated[_name(TARGET[2])] = sample(5)
        repo.publish.return_value = ObservationSnapshot(2, updated)
        with patch.object(storage, 'ServerObservationRepository', return_value=repo):
            token = storage.begin(TARGET[2])
            self.assertEqual(storage.publish(token, sample(5)), sample(5))
            repo.publish.assert_called_once_with(TARGET, sample(5), expected_previous=sample(), expected_catalog_revision=9)
            with self.assertRaises(ServerObservationError):
                storage.publish(token, sample(5))
            with self.assertRaises(ServerObservationError):
                storage.begin('192.0.2.30')


class ServerObservationConsumerTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=storage.ROOT)
        self.addCleanup(temporary.cleanup)
        p = patch.object(service, 'ROOT', Path(temporary.name))
        p.start()
        self.addCleanup(p.stop)
        p = patch.object(storage, 'enabled', return_value=True)
        p.start()
        self.addCleanup(p.stop)
        self.repo = Mock()
        self.repo.read_bound.return_value = (ObservationSnapshot(1, payload()), 9, [TARGET, SECOND])
        p = patch.object(storage, 'ServerObservationRepository', return_value=self.repo)
        p.start()
        self.addCleanup(p.stop)
        self.server = {'id': TARGET[1], 'ip': TARGET[2], 'status': 'offline',
                       'ultima_verificacao': '2099-01-01T00:00:00+00:00', 'senha': 'PRIVATE_SECRET'}

    def test_primary_display_ignores_json_optional_reader_and_catalog_measurement(self):
        with patch.object(service, '_read', side_effect=AssertionError('No native JSON')), \
                patch.object(service.server_connectivity_reader, 'lookup', side_effect=AssertionError('No optional reader')):
            item = service.project(self.server, regional=TARGET[0])
        self.assertEqual(item['status'], 'online')
        self.assertEqual(item['ultima_verificacao'], sample()['ultima_verificacao'])
        self.assertEqual(self.server['status'], 'offline')
        self.assertEqual(list(service.ROOT.iterdir()), [])

    def test_background_batch_uses_one_snapshot_and_does_not_reuse_it_for_next_batch(self):
        servers = [self.server, {'id': SECOND[1], 'ip': SECOND[2]}]
        self.assertEqual(len(service.project_many(servers, regional=TARGET[0])), 2)
        self.repo.read_bound.assert_called_once()
        service.project_many(servers, regional=TARGET[0])
        self.assertEqual(self.repo.read_bound.call_count, 2)

    def test_missing_first_or_inconclusive_observation_never_invents_offline_or_catalog_fallback(self):
        self.server['tentativa_conectividade_em'] = '2099-01-01T00:00:00+00:00'
        first = {'tentativa_em': sample(5)['tentativa_em'], 'coletado_em': None,
                 'coleta_status_confirmada': False, 'coleta_status_origem': 'icmp_ping',
                 'erro_coleta_codigo': 'erro_execucao_ping'}
        for raw in ({}, {_name(TARGET[2]): first}):
            self.repo.read_bound.return_value = (ObservationSnapshot(1, raw), 9, [TARGET, SECOND])
            result = service.project(self.server, regional=TARGET[0])
            self.assertEqual(result['status'], 'unknown')
            self.assertFalse(result['coleta_status_confirmada'])
            self.assertTrue(result['conectividade_desatualizada'])
            self.assertNotIn('ultima_verificacao', result)
            self.assertNotEqual(result.get('tentativa_conectividade_em'), self.server['tentativa_conectividade_em'])
        preserved = sample()
        preserved.update(tentativa_em=sample(5)['tentativa_em'], coletado_em=None,
                         coleta_status_confirmada=False, erro_coleta_codigo='erro_execucao_ping')
        self.repo.read_bound.return_value = (ObservationSnapshot(1, {_name(TARGET[2]): preserved}), 9, [TARGET])
        result = service.project(self.server, regional=TARGET[0])
        self.assertEqual(result['status'], 'online')
        self.assertFalse(result['coleta_status_confirmada'])

    def test_maintenance_and_inactive_status_are_protected(self):
        for extra in ({'status': 'maintenance'}, {'ativo': False, 'status': 'inativo'}):
            item = {**self.server, **extra}
            result = service.project(item, regional=TARGET[0])
            self.assertEqual(result['status'], item['status'])

    def test_sql_unavailable_propagates_without_native_file_or_old_reader_fallback(self):
        self.repo.read_bound.side_effect = ServerObservationError()
        with patch.object(service, '_read') as local, patch.object(service.server_connectivity_reader, 'lookup') as old:
            with self.assertRaises(ServerObservationError):
                service.project(self.server, regional=TARGET[0])
            local.assert_not_called()
            old.assert_not_called()

    def test_optional_reader_shadow_writer_and_file_signal_are_disabled_in_primary_mode(self):
        from services import operational_server_connectivity as shadow
        from services import server_connectivity_signal as signal
        self.assertFalse(service.server_connectivity_reader.enabled())
        self.assertFalse(shadow.automatic_enabled())
        with patch.object(signal.Path, 'read_text', side_effect=AssertionError('No legacy signal')):
            self.assertFalse(signal.request_sync())

    def test_collection_captures_prior_state_before_probe_and_publishes_only_sql(self):
        order = []
        self.repo.read_bound.side_effect = lambda: (order.append('capture') or ObservationSnapshot(1, payload()), 9, [TARGET, SECOND])
        def probe(ip, evidencia):
            order.append('probe')
            evidencia.update(coletado_em=datetime.now(timezone.utc).isoformat(), coleta_status_confirmada=True,
                             coleta_status_origem='icmp_ping', erro_coleta_codigo=None)
            return True
        def publish(target, observation, **kwargs):
            order.append('publish')
            self.assertEqual(kwargs['expected_previous'], sample())
            self.assertEqual(kwargs['expected_catalog_revision'], 9)
            return ObservationSnapshot(2, {_name(TARGET[2]): observation})
        self.repo.publish.side_effect = publish
        with patch('vm_manager.verificar_vm_online', side_effect=probe), \
                patch.object(service, '_read', side_effect=AssertionError('No native JSON')), \
                patch.object(service, '_write', side_effect=AssertionError('No native write')), \
                patch.object(service, 'request_sync') as notify:
            result = service._collect(TARGET[2], max_age=0)
        self.assertTrue(result['coleta_status_confirmada'])
        self.assertEqual(order, ['capture', 'probe', 'publish'])
        notify.assert_not_called()
        self.assertFalse(list(service.ROOT.glob('*.json')))

    def test_publication_failure_does_not_return_success_or_write_a_native_fallback(self):
        self.repo.publish.side_effect = ServerObservationError('conflito')
        def probe(ip, evidencia):
            evidencia.update(coletado_em=None, coleta_status_confirmada=False,
                             coleta_status_origem='icmp_ping', erro_coleta_codigo='erro_execucao_ping')
            return False
        with patch('vm_manager.verificar_vm_online', side_effect=probe), patch.object(service, '_write') as local:
            with self.assertRaises(ServerObservationError):
                service._collect(TARGET[2], max_age=0)
            local.assert_not_called()
        self.assertFalse(list(service.ROOT.glob('*.json')))


class ServerObservationHttpTest(unittest.TestCase):
    def function(self, name, namespace):
        tree = ast.parse((storage.ROOT / 'web_config.py').read_text(encoding='utf-8'))
        node = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
        node.decorator_list = []
        exec(compile(ast.Module([node], type_ignores=[]), 'web_config.py', 'exec'), namespace)
        return namespace[name]

    def test_bulk_waits_for_every_probe_then_invalidates_snapshot_and_skips_inactive(self):
        done = set()
        def future(identifier):
            return SimpleNamespace(result=lambda: done.add(identifier))
        servers = [{'id': 'A', 'ip': TARGET[2]}, {'id': 'B', 'ip': SECOND[2]},
                   {'id': 'C', 'ip': '192.0.2.30', 'ativo': False}]
        def project(server, **kwargs):
            self.assertEqual(done, {'A', 'B'})
            return {**server, 'status': 'online', 'coleta_status_confirmada': True}
        connectivity = SimpleNamespace(submit=Mock(side_effect=[future('A'), future('B')]),
            project=Mock(side_effect=project), FIELDS=service.FIELDS,
            observation_storage=SimpleNamespace(invalidate=Mock()))
        ns = {'gerenciador_regionais': SimpleNamespace(obter_regional=lambda code: {'servidores': servers}),
              'server_connectivity': connectivity, 'jsonify': lambda value: value,
              'RegionalStructureError': ValueError, 'ServerObservationError': ServerObservationError}
        result = self.function('api_testar_todos_servidores', ns)('REG_TEST')
        self.assertTrue(result['success'])
        self.assertEqual(connectivity.submit.call_count, 2)
        self.assertEqual(result['resultados'][2]['status'], 'inativo')
        connectivity.observation_storage.invalidate.assert_called_once()

    def test_http_errors_have_fixed_messages_and_proper_statuses(self):
        ns = {'jsonify': lambda value: value}
        handler = self.function('server_observation_unavailable', ns)
        for code, status in (('conflito', 409), ('dados_invalidos', 400), ('indisponivel', 503)):
            response, actual = handler(ServerObservationError(code))
            self.assertEqual(actual, status)
            self.assertFalse(response['success'])
