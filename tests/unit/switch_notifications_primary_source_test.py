"""Current SQL switch membership must precede notification permission filtering."""
from copy import deepcopy
from contextlib import nullcontext
import json
from unittest.mock import patch
import unittest
from flask import Flask, jsonify

from services import switch_observation_storage as storage
from services.switch_observation_repository import ObservationSnapshot, SwitchObservationError
from tests.unit import switch_notifications_reader_test as fixtures
from tests.unit.vpn_manager_only_test import load_function


class SwitchNotificationsPrimarySourceTest(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.SwitchNotificationsReaderTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.enterContext(patch.object(storage, 'enabled', return_value=True))
        self.enterContext(patch('services.notification_state_primary.enabled', return_value=False))
        self.enterContext(patch('services.switch_metadata_storage.project', side_effect=deepcopy))
        self.raw = {
            'CURRENT': {'hostid': '1', 'status': 'offline', 'regional': 'OLD_ALIAS',
                        'ip': '192.0.2.1', 'ultima_verificacao': '2026-12-17T09:00:00'},
            'DENIED': {'hostid': '2', 'status': 'offline', 'regional': 'OLD_ALIAS',
                       'ultima_verificacao': '2026-12-17T09:00:00'},
            'UNBOUND': {'hostid': '3', 'status': 'offline', 'regional': 'OLD_ALIAS',
                        'ultima_verificacao': '2026-12-17T09:00:00'},
        }
        self.bindings = {('zabbix', '1'): 'REG_TLSV_POA', ('zabbix', '2'): 'REG_DENIED', ('zabbix', '3'): None}
        self.read = self.enterContext(patch.object(storage, 'read_projection', return_value=(
            ObservationSnapshot(200, self.raw), self.bindings)))

    def test_old_cached_ids_and_aliases_do_not_block_or_decide_current_sql_alerts(self):
        old = [{'host': 'STALE_SWITCH', 'hostid': '999', 'status': 'offline', 'regional': 'REG_TLSV_POA'}]
        before = deepcopy(old)
        result, records, _ = self.fixture.payload(old)
        self.assertTrue(result['success'])
        self.assertEqual([row['hostid'] for row in records['switches']], ['1'])
        self.assertEqual(records['switches'][0]['regional'], 'REG_TLSV_POA')
        self.assertEqual(result['notifications'][0]['device'], 'CURRENT')
        self.assertNotIn('STALE_SWITCH', json.dumps(result))
        self.assertNotIn('DENIED', json.dumps(result))
        self.assertNotIn('UNBOUND', json.dumps(result))
        self.assertEqual(old, before)

    def test_new_sql_switch_is_not_hidden_by_empty_or_stale_operational_group(self):
        for fresh in (True, False):
            result, records, _ = self.fixture.payload([], fresh=fresh)
            self.assertEqual([row['hostid'] for row in records['switches']], ['1'])
            self.assertEqual(len(result['notifications']), 1)
            self.assertEqual('switches' in result['stale_groups'], not fresh)

    def test_removed_or_moved_switch_does_not_keep_old_alert_in_previous_scope(self):
        self.bindings[('zabbix', '1')] = 'REG_DENIED'
        old = [{'host': 'CURRENT', 'hostid': '1', 'status': 'offline', 'regional': 'REG_TLSV_POA'}]
        result, records, _ = self.fixture.payload(old)
        self.assertEqual(records['switches'], [])
        self.assertEqual(result['notifications'], [])

    def test_sql_maintenance_and_healthy_state_override_stale_cached_alert(self):
        old = [{'host': 'CURRENT', 'hostid': '1', 'status': 'offline', 'regional': 'REG_TLSV_POA'}]
        self.raw['CURRENT'].update(status='maintenance', em_manutencao=True)
        result, records, _ = self.fixture.payload(old)
        self.assertEqual(records['switches'][0]['status'], 'maintenance')
        self.assertEqual(result['notifications'], [])
        self.raw['CURRENT'].update(status='online', em_manutencao=False)
        result, records, _ = self.fixture.payload(old)
        self.assertEqual(result['notifications'], [])

    def test_exact_occurrence_metadata_is_preserved_and_never_used_for_changed_status(self):
        old = [dict(self.raw['CURRENT'], host='CURRENT', regional='REG_TLSV_POA',
                    changed_at='2026-12-17T08:00:00')]
        result, records, _ = self.fixture.payload(old)
        self.assertEqual(records['switches'][0]['changed_at'], old[0]['changed_at'])
        self.raw['CURRENT']['ultima_verificacao'] = '2026-12-17T09:01:00'
        result, records, _ = self.fixture.payload(old)
        self.assertNotIn('changed_at', records['switches'][0])

    def test_sql_failure_is_propagated_instead_of_returning_empty_or_stale_alerts(self):
        self.read.side_effect = SwitchObservationError('conflito')
        with self.assertRaises(SwitchObservationError):
            self.fixture.payload([])

    def test_actual_notifications_get_recovers_with_one_primary_read_and_preserves_http_conflict(self):
        app = Flask(__name__)
        namespace = {'notification_timing': nullcontext, 'jsonify': jsonify,
            '_notification_payload': lambda: self.fixture.payload([
                {'host': 'STALE', 'hostid': '999', 'regional': 'REG_TLSV_POA', 'status': 'offline'}])[0]}
        app.add_url_rule('/api/notifications', view_func=load_function('api_notifications', namespace))
        app.register_error_handler(SwitchObservationError,
            load_function('switch_observation_unavailable', {'jsonify': jsonify}))
        response = app.test_client().get('/api/notifications')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['notifications'][0]['device'], 'CURRENT')
        self.read.assert_called_once()
        self.read.side_effect = SwitchObservationError('conflito')
        response = app.test_client().get('/api/notifications')
        self.assertEqual(response.status_code, 409)
        self.assertNotIn('notifications', response.get_json())


if __name__ == '__main__':
    unittest.main()
