from copy import deepcopy
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch

from flask import Flask, g

from services import firewall_observation_storage as firewalls
from services import server_observation_storage as servers
from services import server_connectivity
from services import operational_postgres as postgres
from services import http_read_snapshot
from services.server_observation_repository import ObservationSnapshot, _name
from services.server_observation_repository import ServerObservationError
from tests.unit.server_observation_repository_test import TARGET, SECOND, payload


class RuntimeProjectionPerformanceTest(unittest.TestCase):
    def test_49_firewall_region_projections_share_one_published_read(self):
        snapshot = SimpleNamespace(payload={'firewalls_por_regional': {'REG_TEST':[{'serial':'synthetic'}]}})
        repo = Mock(); repo.read_published.return_value = snapshot
        app = Flask(__name__)
        with patch.object(firewalls, 'enabled', return_value=True), \
                patch.object(firewalls, 'FirewallObservationRepository', return_value=repo), \
                app.test_request_context('/regionais'):
            for _ in range(49):
                value = firewalls.read(firewalls.SOURCE_PATH)
                value.payload['firewalls_por_regional'].clear()
            repo.read_published.assert_called_once_with()
            self.assertIn('firewall_snapshot', g.response_stage_ms)
            self.assertEqual(len(snapshot.payload['firewalls_por_regional']), 1)

    def test_firewall_snapshot_is_not_reused_across_requests_with_shared_app_context(self):
        repo = Mock(); repo.read_published.return_value = SimpleNamespace(payload={'synthetic':1})
        app = Flask(__name__)
        with patch.object(firewalls, 'enabled', return_value=True), \
                patch.object(firewalls, 'FirewallObservationRepository', return_value=repo), app.app_context():
            with app.test_request_context('/regionais'): firewalls.read(firewalls.SOURCE_PATH)
            repo.read_published.return_value = SimpleNamespace(payload={'synthetic':2})
            with app.test_request_context('/regionais'):
                self.assertEqual(firewalls.read(firewalls.SOURCE_PATH).payload['synthetic'], 2)
        self.assertEqual(repo.read_published.call_count, 2)

    def test_firewall_write_failure_invalidates_http_snapshot(self):
        repo = Mock(); repo.read_published.return_value = SimpleNamespace(payload={})
        repo.save.side_effect = RuntimeError('Synthetic uncertain commit')
        token = firewalls.Publication(source=firewalls.SOURCE_PATH.resolve(), primary=True, revision=1)
        with patch.object(firewalls, 'enabled', return_value=True), \
                patch.object(firewalls, 'FirewallObservationRepository', return_value=repo), \
                Flask(__name__).test_request_context('/firewalls', method='POST'):
            firewalls.read(firewalls.SOURCE_PATH)
            with self.assertRaises(RuntimeError): firewalls.publish(firewalls.SOURCE_PATH, {}, token)
            firewalls.read(firewalls.SOURCE_PATH)
        self.assertEqual(repo.read_published.call_count, 2)

    def test_77_server_lookups_copy_individual_evidence_not_whole_snapshot(self):
        evidence = payload()
        bound = (ObservationSnapshot(1, evidence), 9, [TARGET, SECOND])
        repo = Mock(); repo.read_bound.return_value = bound
        original_copy = deepcopy
        copies = []
        def copy(value):
            copies.append(value is bound)
            return original_copy(value)
        with patch.object(servers, 'enabled', return_value=True), \
                patch.object(servers, 'ServerObservationRepository', return_value=repo), \
                patch.object(servers, 'deepcopy', side_effect=copy), \
                Flask(__name__).test_request_context('/api/notifications'):
            for _ in range(77):
                value = servers.lookup({'id':TARGET[1], 'ip':TARGET[2]}, TARGET[0])
                value['status'] = 'synthetic-mutated'
            repo.read_bound.assert_called_once_with()
            self.assertEqual(sum(copies), 0)
            public = servers.bound()
            public[0].payload.clear()
            self.assertEqual(servers.read_address(TARGET[2]), evidence[_name(TARGET[2])])
        self.assertEqual(sum(copies), 1)

    def test_lookup_rejects_other_identity_and_new_request_sql_failure(self):
        repo = Mock(); repo.read_bound.return_value = (ObservationSnapshot(1,payload()),9,[TARGET,SECOND])
        app = Flask(__name__)
        with patch.object(servers, 'enabled', return_value=True), \
                patch.object(servers, 'ServerObservationRepository', return_value=repo), app.app_context():
            with app.test_request_context('/regionais'):
                self.assertIsNone(servers.lookup({'id':'WRONG','ip':TARGET[2]}, TARGET[0]))
                self.assertIsNotNone(servers.lookup({'id':TARGET[1],'ip':TARGET[2]}, TARGET[0]))
            repo.read_bound.side_effect = ServerObservationError()
            with app.test_request_context('/regionais'), self.assertRaises(ServerObservationError):
                servers.lookup({'id':TARGET[1],'ip':TARGET[2]}, TARGET[0])

    def test_77_projected_servers_validate_read_configuration_once_in_batch(self):
        repo = Mock(); repo.read_bound.return_value = (ObservationSnapshot(1,payload()),9,[TARGET,SECOND])
        records = [{'id':TARGET[1], 'ip':TARGET[2], 'regional':TARGET[0]} for _ in range(77)]
        with patch.object(servers, 'enabled', return_value=True) as selected, \
                patch.object(servers, 'ServerObservationRepository', return_value=repo), \
                Flask(__name__).test_request_context('/api/notifications'):
            result = server_connectivity.project_many(records, audit_surface='notificacoes')
            self.assertEqual(len(result),77)
            selected.assert_called_once_with()
            repo.read_bound.assert_called_once_with()

    def test_fresh_writer_revalidates_source_even_after_display_snapshot(self):
        repo = Mock(); repo.read_bound.return_value = (ObservationSnapshot(1,payload()),9,[TARGET,SECOND])
        with patch.object(servers, 'enabled', side_effect=[True, False]), \
                patch.object(servers, 'ServerObservationRepository', return_value=repo), \
                Flask(__name__).test_request_context('/regionais'):
            self.assertIsNotNone(servers.lookup({'id':TARGET[1],'ip':TARGET[2]},TARGET[0]))
            with self.assertRaises(ServerObservationError): servers.begin(TARGET[2])

    def test_sql_credential_and_connection_timings_never_include_secret(self):
        with patch('services.operational_postgres_credentials.read_collector_password', return_value='SYNTHETIC_SECRET'), \
                patch.dict(sys.modules, {'psycopg':SimpleNamespace(connect=Mock(return_value=object()))}), \
                Flask(__name__).test_request_context('/api/notifications'):
            postgres.connect_collector(read_only=True)
            self.assertIn('sql_credential', g.response_stage_ms)
            self.assertIn('sql_connect', g.response_stage_ms)
            self.assertNotIn('SECRET', str(g.response_stage_ms))

    def test_no_http_context_or_explicit_invalidation_always_loads_fresh(self):
        load = Mock(side_effect=[1,2,3,4])
        self.assertEqual(http_read_snapshot.read_once('synthetic',None,load),1)
        self.assertEqual(http_read_snapshot.read_once('synthetic',None,load),2)
        with Flask(__name__).test_request_context('/'):
            self.assertEqual(http_read_snapshot.read_once('synthetic',None,load),3)
            self.assertEqual(http_read_snapshot.read_once('synthetic',None,load),3)
            http_read_snapshot.invalidate('synthetic')
            self.assertEqual(http_read_snapshot.read_once('synthetic',None,load),4)


if __name__ == '__main__':
    unittest.main()
