from copy import deepcopy
import os
from threading import Event, Thread
import unittest
from unittest.mock import Mock, patch

from flask import Flask, current_app, g, has_request_context, request

from services import maintenance_snapshot as service
from tests.unit.vpn_manager_only_test import load_function


class MaintenanceSnapshotTest(unittest.TestCase):
    def setUp(self):
        clock_patch = patch.object(service, 'monotonic', return_value=100)
        thread_patch = patch.object(service, 'Thread')
        self.clock = clock_patch.start()
        self.thread = thread_patch.start()
        self.addCleanup(clock_patch.stop)
        self.addCleanup(thread_patch.stop)
        self.manager = Mock()
        self.manager.obter_hosts_em_manutencao_direta.return_value = [{'ip': '192.0.2.1', 'maintenance_scope': 'direct'}]
        self.manager.obter_hosts_em_manutencao.return_value = [
            {'ip': '192.0.2.1', 'hostid': 'host', 'maintenanceid': 'synthetic'}]
        self.manager._call_api.return_value = {'result': [
            {'maintenanceid': 'synthetic', 'hostgroups': [], 'hosts': [{'hostid': 'host'}]}]}
        self.reader = service.MaintenanceReader(self.manager, Mock())

    def test_cold_reads_never_call_network_and_single_refresh_is_scheduled(self):
        for _ in range(20):
            with self.assertRaises(service.MaintenanceUnavailable):
                self.reader.read('hosts')
        self.manager.assert_not_called()
        self.manager.obter_hosts_em_manutencao_direta.assert_not_called()
        self.manager.obter_hosts_em_manutencao.assert_not_called()
        self.manager.obter_manutencoes_ativas.assert_not_called()
        self.thread.assert_called_once()
        self.assertTrue(self.thread.call_args.kwargs['daemon'])

    def test_complete_snapshot_is_detached_and_reused_without_network(self):
        self.reader._refresh()
        hosts = self.reader.read('hosts')
        hosts[0]['ip'] = 'changed'
        self.assertEqual(self.reader.read('hosts')[0]['ip'], '192.0.2.1')
        self.assertEqual(self.reader.read('windows')[0]['maintenanceid'], 'synthetic')
        self.thread.assert_not_called()
        self.manager.obter_hosts_em_manutencao.assert_called_once_with(cache_seconds=0)
        self.assertEqual(self.manager._call_api.call_count, 1)

    def test_real_worker_does_not_make_navigation_wait_for_a_blocked_api(self):
        started, release, finished = Event(), Event(), Event()
        threads = []
        def blocked(**kwargs):
            started.set()
            release.wait(2)
            finished.set()
            return []
        def factory(**kwargs):
            thread = Thread(**kwargs)
            threads.append(thread)
            return thread
        self.manager.obter_hosts_em_manutencao.side_effect = blocked
        try:
            with patch.object(service, 'Thread', side_effect=factory):
                with self.assertRaises(service.MaintenanceUnavailable):
                    self.reader.read('hosts')
            self.assertTrue(started.wait(1))
            self.assertFalse(finished.is_set())
        finally:
            release.set()
            for thread in threads:
                thread.join(2)
        self.assertEqual(self.reader.read('hosts'), [])

    def test_partial_response_or_missing_bindings_never_removes_known_maintenance(self):
        self.reader._refresh()
        original = deepcopy(self.reader._snapshot)
        for response in ({'error': 'SECRET'}, {'result': []},
                         {'result': [{'maintenanceid': 'synthetic'}]}):
            self.manager._call_api.return_value = response
            self.reader._refresh()
            self.assertEqual(self.reader._snapshot, original)

    def test_group_window_does_not_become_direct_device_maintenance(self):
        self.manager.obter_hosts_em_manutencao.return_value = [
            {'ip': '192.0.2.1', 'hostid': 'one', 'maintenanceid': 'group'},
            {'ip': '192.0.2.2', 'hostid': 'two', 'maintenanceid': 'direct'},
        ]
        self.manager._call_api.return_value = {'result': [
            {'maintenanceid': 'group', 'hosts': [], 'hostgroups': [{'name': 'REG_TEST'}]},
            {'maintenanceid': 'direct', 'hosts': [{'hostid': 'two'}], 'hostgroups': []},
        ]}
        self.reader._refresh()
        self.assertEqual([host['hostid'] for host in self.reader.read('hosts')], ['two'])
        self.assertEqual(len(self.reader.read('windows')), 2)

    def test_refresh_does_not_block_reads_and_failure_never_publishes_false_empty(self):
        self.reader._refresh()
        self.clock.return_value = 161
        self.assertTrue(self.reader.read('hosts'))
        self.thread.assert_called_once()
        self.manager._call_api.side_effect = RuntimeError('SECRET')
        self.reader._refresh()
        self.assertTrue(self.reader.read('hosts'))
        self.assertNotIn('SECRET', str(self.reader.logger.mock_calls))
        self.clock.return_value = 221
        with self.assertRaises(service.MaintenanceUnavailable):
            self.reader.read('hosts')

    def test_successful_empty_is_distinct_from_unavailable_or_malformed(self):
        self.reader._refresh()
        original = deepcopy(self.reader._snapshot)
        self.manager.obter_hosts_em_manutencao.return_value = None
        self.reader._refresh()
        self.assertEqual(self.reader._snapshot, original)
        self.manager.obter_hosts_em_manutencao.return_value = []
        self.reader._refresh()
        self.assertEqual(self.reader.read('hosts'), [])

    def test_clock_regression_and_thread_failure_do_not_confirm_absence(self):
        self.reader._refresh()
        self.clock.return_value = 99
        with self.assertRaises(service.MaintenanceUnavailable):
            self.reader.read('hosts')
        self.clock.return_value = 221
        self.thread.return_value.start.side_effect = RuntimeError()
        with self.assertRaises(service.MaintenanceUnavailable):
            self.reader.read('hosts')
        self.assertFalse(self.reader._running)

    def test_runtime_and_manager_identity_cannot_reuse_another_snapshot(self):
        with patch.object(service, '_reader', self.reader), patch.dict(os.environ, {'COMPUTERNAME': 'OTHER'}):
            with self.assertRaises(service.MaintenanceUnavailable):
                service.read_snapshot(self.manager, 'hosts')
        self.reader._refresh()
        with patch.object(service, '_reader', self.reader), patch.dict(os.environ, {
                'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}):
            with self.assertRaises(service.MaintenanceUnavailable):
                service.read_snapshot(Mock(), 'hosts')

    def test_html_helper_warns_once_and_preserves_explicit_action_behavior(self):
        flash = Mock()
        namespace = {'has_request_context': has_request_context, 'request': request, 'g': g,
                     'current_app': current_app, 'flash': flash, 'gerenciador_switches': self.manager}
        helper = load_function('_maintenance_for_display', namespace)
        app = Flask(__name__)
        with app.test_request_context('/'), patch.object(service, 'read_snapshot', side_effect=service.MaintenanceUnavailable):
            self.assertIsNone(helper('hosts'))
            self.assertIsNone(helper('windows'))
        flash.assert_called_once()
        self.manager.obter_hosts_em_manutencao_direta.assert_not_called()
        with app.test_request_context('/', method='POST'):
            self.assertTrue(helper('hosts'))
        self.manager.obter_hosts_em_manutencao_direta.assert_called_once_with(cache_seconds=0)


if __name__ == '__main__':
    unittest.main()
