"""Native reconciliation never changes identity, scope, storage or collection cadence."""

from copy import deepcopy
from datetime import timedelta
import unittest
from unittest.mock import patch

from services import ap_operational as operational
from tests.unit import ap_notifications_reader_test as notices
from tests.unit.operational_ap_shadow_test import NOW, REGIONS

REGIONAL_CATALOG = REGIONS['regionais']

class ApOperationalReconciliationTest(unittest.TestCase):
    setUp = notices.ApNotificationsReaderTest.setUp
    prepare = notices.ApNotificationsReaderTest.prepare
    enable = notices.ApNotificationsReaderTest.enable
    load = notices.ApNotificationsReaderTest.load
    offline = notices.ApNotificationsReaderTest.offline
    notices = notices.ApNotificationsReaderTest.notices

    def observations(self, **changes):
        source = deepcopy(self.native)
        source['aps'][0].update(changes)
        return operational.prepare_observations(source, REGIONAL_CATALOG, now=NOW + timedelta(seconds=1))

    def previous(self, **changes):
        return {**self.record, 'regional': 'REG_BAHIA',
                'coletado_em': (NOW - timedelta(minutes=34)).isoformat(),
                'changed_at': 'original-event', 'updated_at': 'old-map-clock',
                'ultima_verificacao': 'old-check', 'private_metadata': {'preserve': True}, **changes}

    def reconcile(self, rows, observations=None):
        return operational.reconcile_records(rows, self.observations() if observations is None else observations,
                                             regional='REG_BAHIA', now=NOW + timedelta(seconds=1))

    def test_new_native_measurement_updates_only_known_records_without_mutating_inputs(self):
        rows = [self.previous(clientes=999, status='offline')]
        source = deepcopy(rows)
        observations = self.observations()
        before = deepcopy(observations)
        result = self.reconcile(rows, observations)
        self.assertEqual(rows, source)
        self.assertEqual(observations, before)
        self.assertEqual(result[0]['clientes'], self.record['clientes'])
        self.assertEqual(result[0]['status'], 'online')
        self.assertEqual(result[0]['coletado_em'], self.record['coletado_em'])
        self.assertEqual(result[0]['changed_at'], NOW.isoformat())
        self.assertEqual(result[0]['private_metadata'], {'preserve': True})
        self.assertEqual(result[0]['mac'], rows[0]['mac'])

    def test_unchanged_offline_alert_preserves_identity_and_read_state(self):
        self.offline()
        row = self.previous(status='offline')
        before = self.center.build_notifications({'aps': [row]})
        self.center.mark_notifications_seen('user', [before[0]['id']], self.notice_path)
        self.center.dismiss_notifications('other', [before[0]['id']], self.notice_path)
        after = self.center.build_notifications({'aps': self.reconcile([row])})
        self.assertEqual(before, after)
        self.assertTrue(self.center.decorate_with_read_state('user', after, self.notice_path)[0][0]['read'])
        self.assertEqual(self.center.decorate_with_read_state('other', after, self.notice_path), ([], 0))

    def test_missing_event_clock_uses_previous_evidence_not_latest_collection(self):
        self.offline()
        row = self.previous(status='offline')
        del row['changed_at']
        before = self.center.build_notifications({'aps': [row]})
        after = self.center.build_notifications({'aps': self.reconcile([row])})
        self.assertEqual(before, after)

    def test_absence_is_not_removal_and_does_not_create_new_inventory(self):
        missing = self.previous(mac='00:11:22:33:44:66')
        self.assertEqual(self.reconcile([missing]), [missing])
        self.assertEqual(self.reconcile([]), [])

    def test_older_same_clock_conflict_missing_or_future_clock_are_preserved(self):
        for stamp in (self.record['coletado_em'], (NOW + timedelta(minutes=1)).isoformat(), None, 'invalid'):
            with self.subTest(stamp=stamp):
                row = self.previous(coletado_em=stamp, clientes=999)
                self.assertEqual(self.reconcile([row]), [row])

    def test_identity_scope_evidence_and_maintenance_are_not_overridden(self):
        for changes in ({'mac': None}, {'site_id': 'OTHER'}, {'site': 'OTHER'}, {'regional': 'REG_OTHER'},
                        {'codigo_regional': 'REG_OTHER'}, {'controladora_id': 'OTHER'},
                        {'em_manutencao': True}, {'em_manutencao': 'invalid'}, {'ativo': False}, {'ativo': 'yes'},
                        {'status': 'maintenance'}, {'status': 'inativo'}, {'coleta_status_confirmada': False}):
            with self.subTest(changes=changes):
                row = self.previous(**changes)
                self.assertEqual(self.reconcile([row]), [row])

    def test_duplicate_operational_identity_is_not_reconciled(self):
        rows = [self.previous(), self.previous(nome='duplicate')]
        self.assertEqual(self.reconcile(rows), rows)

    def test_source_maintenance_and_unconfirmed_collection_keep_original(self):
        row = self.previous()
        for changes in ({'em_manutencao': True}, {'status': 'maintenance'}):
            self.assertEqual(self.reconcile([row], self.observations(**changes)), [row])
        source = deepcopy(self.native)
        source['aps'][0]['coleta_status_confirmada'] = False
        with self.assertRaises(ValueError):
            operational.prepare_observations(source, REGIONAL_CATALOG, now=NOW)

    def test_future_and_duplicate_native_identity_are_rejected(self):
        with self.assertRaises(ValueError):
            operational.prepare_observations(self.native, REGIONAL_CATALOG, now=NOW - timedelta(seconds=1))
        source = deepcopy(self.native)
        source['aps'].append(deepcopy(source['aps'][0]))
        with self.assertRaises(ValueError):
            operational.prepare_observations(source, REGIONAL_CATALOG, now=NOW)

    def test_stale_native_observations_are_not_used(self):
        observations = operational.prepare_observations(self.native, REGIONAL_CATALOG, now=NOW + timedelta(hours=7))
        self.assertEqual(observations, {})

    def test_notification_helper_reconciles_before_sql_without_query_or_source_mutation(self):
        self.load()
        source = deepcopy(self.native)
        row = self.previous(status='offline')
        namespace = {'load_data': lambda key: source, '_display_regional_catalog': lambda: REGIONAL_CATALOG}
        from tests.unit.vpn_manager_only_test import load_function
        helper = load_function('_projetar_antenas_notificacoes', namespace)
        with patch.object(operational, 'datetime', wraps=operational.datetime) as clock, \
                patch.object(notices.reader, 'fetch_snapshot') as fetch:
            clock.now.return_value = NOW + timedelta(seconds=1)
            result = helper([row])
        fetch.assert_not_called()
        self.assertEqual(source, self.native)
        self.assertEqual(result[0]['status'], 'online')
        self.assertEqual(notices.reader.read_audit_snapshot()['por_superficie']['notificacoes']['fontes'],
                         {'postgresql': 1, 'cache_local': 0})

    def test_disabled_pilot_never_prepares_native_observations(self):
        namespace = {'load_data': lambda key: self.native}
        from tests.unit.vpn_manager_only_test import load_function
        helper = load_function('_projetar_antenas_notificacoes', namespace)
        with patch.object(operational, 'prepare_observations') as prepare:
            self.assertEqual(helper([self.previous()]), [self.previous()])
        prepare.assert_not_called()

    def test_invalid_native_cache_keeps_original_operational_records(self):
        self.load()
        source = deepcopy(self.native)
        source['aps'][0]['site_id'] = 'OTHER'
        namespace = {'load_data': lambda key: source, '_display_regional_catalog': lambda: REGIONAL_CATALOG}
        from tests.unit.vpn_manager_only_test import load_function
        helper = load_function('_projetar_antenas_notificacoes', namespace)
        row = self.previous(status='offline')
        self.assertEqual(helper([row]), [row])

    def test_explicit_recovery_removes_old_alert_and_new_failure_uses_real_collection_clock(self):
        row = self.previous(status='offline')
        self.assertEqual(self.center.build_notifications({'aps': self.reconcile([row])}), [])
        self.offline()
        row = self.previous(status='online')
        result = self.reconcile([row])
        self.assertEqual(result[0]['changed_at'], NOW.isoformat())
        self.assertEqual(self.center.build_notifications({'aps': result})[0]['occurred_at'], NOW.isoformat())

    def test_unconfirmed_duplicate_cannot_replace_validated_evidence(self):
        source = deepcopy(self.native)
        source['aps'].append({**source['aps'][0], 'coleta_status_confirmada': False, 'clientes': 999})
        observations = operational.prepare_observations(source, REGIONAL_CATALOG, now=NOW)
        self.assertEqual(self.reconcile([self.previous()], observations)[0]['clientes'], self.record['clientes'])

    def test_actual_notification_route_filters_scope_before_native_reconciliation(self):
        self.load()
        records = [self.previous(status='offline'), self.previous(regional='REG_OTHER', nome='DENIED')]
        with patch.object(operational, 'datetime', wraps=operational.datetime) as clock, \
                patch.object(operational, 'prepare_observations', wraps=operational.prepare_observations) as prepare, \
                patch.object(notices.reader, 'fetch_snapshot') as fetch:
            clock.now.return_value = NOW + timedelta(seconds=1)
            result, projected, cache = self.notices(records, native_source=self.native)
        fetch.assert_not_called()
        prepare.assert_called_once()
        cache.assert_called_once_with('unifi')
        self.assertEqual(len(projected['aps']), 1)
        self.assertEqual(projected['aps'][0]['status'], 'online')
        self.assertNotIn('DENIED', repr(result))
        self.assertEqual(result['notifications'], [])

    def test_denied_stale_and_empty_groups_do_not_prepare_or_load_native_cache(self):
        self.load()
        for options in ({'allowed': []}, {'fresh': False}, {'records': []}):
            with patch.object(operational, 'prepare_observations') as prepare:
                _, _, cache = self.notices(native_source=self.native, **options)
            prepare.assert_not_called()
            cache.assert_not_called()


if __name__ == '__main__':
    unittest.main()
