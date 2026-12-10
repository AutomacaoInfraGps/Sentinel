"""AP notification validation preserves existing alerts, scope and per-user read state."""

from copy import deepcopy
from datetime import datetime
import importlib.util
import io
import json
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_ap_reader as audit
from services import ap_reader as reader
from services.operational_ap_postgres import prepare_ap_snapshot, _row_digest
from tests.unit import ap_reader_test as fixtures
from tests.unit.operational_ap_shadow_test import NOW, REGIONS
from tests.unit.vpn_manager_only_test import load_function


class ApNotificationsReaderTest(unittest.TestCase):
    prepare = fixtures.ApReaderTest.prepare
    enable = fixtures.ApReaderTest.enable
    load = fixtures.ApReaderTest.load

    def setUp(self):
        fixtures.ApReaderTest.setUp(self)
        spec = importlib.util.spec_from_file_location('_ap_notice_fixture', reader.ROOT / 'notification_center.py')
        self.center = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'config': types.SimpleNamespace(PROJECT_ROOT=self.config.parent)}):
            spec.loader.exec_module(self.center)
        self.notice_path = self.config.parent / 'notifications.json'

    def notices(self, records=None, *, fresh=True, allowed=None, username='user', other_groups=None,
                controller=None, fail_cache=False, native_source=None):
        records = deepcopy([dict(self.record, regional='REG_BAHIA')] if records is None else records)
        state = {'groups': {'aps': {'records': records, 'updated_at': 'fresh' if fresh else 'stale'},
                            **(other_groups or {})}}
        before = deepcopy(state)
        permitted = set(['REG_BAHIA'] if allowed is None else allowed)
        filtering = MagicMock(side_effect=lambda rows, groups, **kwargs: [
            row for row in rows if row.get('regional') in permitted])
        builder = MagicMock(wraps=self.center.build_notifications)
        cache = MagicMock(return_value={'controller': self.native['controller'] if controller is None else controller})
        if native_source is not None:
            cache.return_value = deepcopy(native_source)
        if fail_cache:
            cache.side_effect = OSError('SECRET')
        namespace = {
            'load_operational_state': lambda: state, 'snapshot_is_fresh': lambda stamp: stamp == 'fresh',
            '_current_user_groups': lambda: ['synthetic'], '_available_regional_codes': lambda: ['REG_BAHIA', 'REG_OTHER'],
            'filter_records': filtering, '_reconcile_notification_servers': lambda rows: rows,
            'fortimanager_vpn_reader': types.SimpleNamespace(project_records=lambda records, **kwargs: records),
            '_projetar_switches_notificacoes': lambda rows: rows, 'can_operate_sentinel': lambda groups: False,
            'build_notifications': builder, '_notification_orphan_vpn_names': lambda rows: set(),
            'load_alertad_notifications': lambda *args, **kwargs: [],
            'load_access_review_notifications': lambda *args, **kwargs: [],
            'sort_notifications': self.center.sort_notifications, 'load_data': cache,
            '_display_regional_catalog': lambda: REGIONS['regionais'],
            '_mapa_carregar_cache': lambda **kwargs: ({}, 0), '_mapa_refresh_esta_em_andamento': lambda: False,
            'decorate_with_read_state': lambda user, items: self.center.decorate_with_read_state(user, items, self.notice_path),
            'current_user': types.SimpleNamespace(get_id=lambda: username),
            'current_app': types.SimpleNamespace(logger=MagicMock()), 'ENV_CONFIG': {},
        }
        load_function('_projetar_antenas_notificacoes', namespace)
        result = load_function('_notification_payload', namespace)()
        self.assertEqual(state, before)
        self.assertEqual(filtering.call_count, 7)
        return result, builder.call_args.args[0], cache

    def offline(self):
        self.native['aps'][0]['status'] = 'offline'
        self.publication = prepare_ap_snapshot(self.native, REGIONS, NOW)
        self.aps = list(self.publication.catalog.aps)
        self.sites = list(self.publication.sites)
        self.markers = [(*row[:2], row[11], _row_digest(self.publication, row)) for row in self.aps]
        self.snapshot = self.prepare()
        self.record = deepcopy(self.native['aps'][0])

    def test_permission_filters_precede_projection_and_cache_endpoint_is_loaded_once_without_sql(self):
        self.load()
        records = [dict(self.record, regional='REG_BAHIA', em_manutencao=False),
                   dict(self.record, regional='REG_OTHER', nome='DENIED')]
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            result, projected, cache = self.notices(records)
        fetch.assert_not_called()
        cache.assert_called_once_with('unifi')
        project.assert_called_once_with(records[:1], controller=self.native['controller'], regional='REG_BAHIA',
                                        maintenance_overlay=True, audit_surface='notificacoes')
        self.assertEqual(projected['aps'], records[:1])
        self.assertNotIn('DENIED', repr(result))
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['notificacoes']['fontes'],
                         {'postgresql': 1, 'cache_local': 0})

    def test_stale_empty_and_denied_groups_never_load_endpoint_or_reader(self):
        self.load()
        for options in ({'fresh': False}, {'allowed': []}, {'records': []}):
            with patch.object(reader, 'project_records') as project:
                result, _, cache = self.notices(**options)
            project.assert_not_called()
            cache.assert_not_called()
            if options.get('fresh') is False:
                self.assertIn('aps', result['stale_groups'])
                self.assertFalse(result['snapshot_fresh'])

    def test_offline_alert_uses_original_status_message_and_event_clock(self):
        self.offline()
        self.load()
        record = dict(self.record, regional='REG_BAHIA', changed_at='2026-11-17T09:00:00',
                      ultima_verificacao='legacy-ui-clock', updated_at='map-save-clock')
        result, projected, _ = self.notices([record])
        self.assertEqual(projected['aps'], [record])
        expected = self.center.build_notifications({'aps': [record]})
        self.assertEqual(result['notifications'], [dict(item, read=False) for item in expected])
        self.assertEqual(result['notifications'][0]['type'], 'aps')
        self.assertEqual(result['notifications'][0]['occurred_at'], record['changed_at'])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['notificacoes']['fontes']['postgresql'], 1)

    def test_whitespace_in_site_name_keeps_notification_data_and_identity_while_validating_sql(self):
        self.offline()
        record = dict(self.record, regional='REG_BAHIA', site=' V021_BAHIA ', changed_at='original-event-clock')
        initial, _, _ = self.notices([record])
        self.load()
        result, projected, _ = self.notices([record])
        self.assertEqual(result, initial)
        self.assertEqual(projected['aps'], [record])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['notificacoes']['fontes'],
                         {'postgresql': 1, 'cache_local': 1})

    def test_identity_binding_evidence_and_protected_state_conflicts_keep_existing_alerts(self):
        self.load()
        for changes in ({'status': 'offline'}, {'ativo': False}, {'em_manutencao': True},
                        {'status': 'maintenance'}, {'coleta_status_confirmada': False},
                        {'site_id': 'OTHER'}, {'codigo_regional': 'REG_OTHER'},
                        {'mac': '00:11:22:33:44:66'}, {'coletado_em': None},
                        {'coletado_em': '2026-11-17T11:59:00Z'}, {'coletado_em': '2026-11-17T12:00:01Z'},
                        {'clientes': 99}, {'firmware': 'OTHER'}):
            record = dict(self.record, regional='REG_BAHIA', **changes)
            result, projected, _ = self.notices([record])
            self.assertEqual(projected['aps'], [record])
            expected = self.center.build_notifications({'aps': [record]})
            self.assertEqual(result['notifications'], [dict(item, read=False) for item in expected])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['notificacoes']['fontes']['postgresql'], 0)

    def test_missing_changed_or_failed_controller_cache_preserves_local_alert(self):
        self.offline()
        self.load()
        for options in ({'controller': {}}, {'controller': {'ip': '192.0.2.99', 'porta': 8443}}, {'fail_cache': True}):
            result, projected, _ = self.notices(**options)
            self.assertEqual(projected['aps'][0]['status'], 'offline')
            self.assertEqual(len(result['notifications']), 1)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['notificacoes']['fontes']['postgresql'], 0)

    def test_disabled_expired_and_failed_reading_do_not_drop_offline_alerts(self):
        self.offline()
        for mode in ('disabled', 'expired', 'failed'):
            self.load()
            if mode == 'disabled':
                self.config.write_text('{"enabled":false}')
            with patch.object(reader, 'monotonic', return_value=111 if mode == 'expired' else 100), \
                    patch.object(reader, 'fetch_snapshot') as fetch:
                if mode == 'failed':
                    with patch.object(reader, 'project_records', side_effect=RuntimeError('SECRET')):
                        result, projected, _ = self.notices()
                else:
                    result, projected, _ = self.notices()
            fetch.assert_not_called()
            self.assertEqual(projected['aps'][0]['status'], 'offline')
            self.assertEqual(len(result['notifications']), 1)

    def test_alert_read_dismiss_and_user_isolation_stay_stable_after_sql_validation(self):
        self.offline()
        initial, _, _ = self.notices()
        notice_id = initial['notifications'][0]['id']
        self.center.mark_notifications_seen('user', [notice_id], self.notice_path)
        self.load()
        result, _, _ = self.notices()
        self.assertEqual(result['notifications'][0]['id'], notice_id)
        self.assertEqual(result['unread_count'], 0)
        self.center.dismiss_notifications('user', [notice_id], self.notice_path)
        self.assertEqual(self.notices()[0]['notifications'], [])
        self.assertEqual(self.notices(username='other')[0]['unread_count'], 1)

    def test_multiple_scoped_batches_share_one_endpoint_read_and_never_merge_addresses(self):
        self.load()
        records = [dict(self.record, regional='REG_BAHIA'), dict(self.record, regional='REG_OTHER')]
        _, projected, cache = self.notices(records, allowed=['REG_BAHIA', 'REG_OTHER'])
        self.assertEqual(projected['aps'], records)
        cache.assert_called_once_with('unifi')
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['notificacoes']['fontes'],
                         {'postgresql': 1, 'cache_local': 1})

    def test_other_groups_freshness_and_radio_metadata_are_unchanged(self):
        self.load()
        groups = {'links': {'records': [{'nome': 'WAN', 'regional': 'REG_BAHIA', 'status': 'offline'}],
                            'updated_at': 'stale'}}
        record = dict(self.record, regional='REG_BAHIA', radios_nativos={'version': 1, 'raw': [1]},
                      credential_ref='SECRET')
        result, projected, _ = self.notices([record], other_groups=groups)
        self.assertEqual(projected['aps'], [record])
        self.assertEqual(projected['links'], groups['links']['records'])
        self.assertIn('links', result['stale_groups'])
        self.assertEqual([item['type'] for item in result['notifications']], ['links'])

    def test_audit_reports_only_aggregate_notification_counts_without_sql_or_identities(self):
        self.load()
        self.notices()
        reader._publish_status('leitura_preparada', 1)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, patch.object(reader, 'fetch_snapshot') as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertEqual(result['leituras_observadas']['por_superficie']['notificacoes']['fontes']['postgresql'], 1)
        self.assertEqual(result['leituras_observadas']['fontes']['postgresql'], 0)
        for value in ('PRIVATE', self.record['mac'], self.record['ip']):
            self.assertNotIn(value, output.getvalue())


if __name__ == '__main__':
    unittest.main()
