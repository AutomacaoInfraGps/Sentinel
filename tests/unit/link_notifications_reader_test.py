"""Link notifications retain scope, freshness, alert rules and per-user read state."""

from copy import deepcopy
from datetime import datetime
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_link_reader as audit
from services import link_reader as reader
from services import notification_state_primary as primary
from services.operational_link_postgres import prepare_link_snapshot, _row_digest
from tests.unit import link_reader_test as fixtures
from tests.unit.operational_link_postgres_audit_test import payload
from tests.unit.vpn_manager_only_test import load_function


ROOT = Path(__file__).resolve().parents[2]


class LinkNotificationsReaderTest(unittest.TestCase):
    enable = fixtures.LinkReaderTest.enable
    load = fixtures.LinkReaderTest.load

    def setUp(self):
        fixtures.LinkReaderTest.setUp(self)
        # These tests exercise JSON marks in a temporary fixture, not the host's bell backend.
        for context in (
            patch.object(primary, 'CONFIG_PATH', self.config.parent / 'bell-storage.json'),
            patch.object(primary, 'REQUIRED_PATH', self.config.parent / 'bell-sql-only.json'),
            patch.object(primary, 'user_state', side_effect=AssertionError('No bell SQL reads')),
            patch.object(primary, 'record', side_effect=AssertionError('No bell SQL writes')),
        ):
            context.start()
            self.addCleanup(context.stop)
        spec = importlib.util.spec_from_file_location('_link_notice_fixture', ROOT / 'notification_center.py')
        self.center = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'config': types.SimpleNamespace(PROJECT_ROOT=self.config.parent)}):
            spec.loader.exec_module(self.center)
        self.notice_path = self.config.parent / 'notifications.json'

    def notices(self, records=None, *, fresh=True, allowed=None, username='user', other_groups=None):
        records = deepcopy(records if records is not None else [dict(self.record, regional='REG_A')])
        state = {'groups': {'links': {'records': records, 'updated_at': 'fresh' if fresh else 'stale'},
                            **(other_groups or {})}}
        before = deepcopy(state)
        permitted = set(allowed if allowed is not None else ['REG_A'])
        filtering = MagicMock(side_effect=lambda rows, groups, **kwargs: [
            row for row in rows if row.get('regional') in permitted])
        builder = MagicMock(wraps=self.center.build_notifications)
        namespace = {
            'load_operational_state': lambda: state, 'snapshot_is_fresh': lambda stamp: stamp == 'fresh',
            '_current_user_groups': lambda: ['synthetic'], '_available_regional_codes': lambda: ['REG_A', 'REG_B'],
            'filter_records': filtering, '_reconcile_notification_servers': lambda rows: rows,
            'fortimanager_vpn_reader': types.SimpleNamespace(project_records=lambda records, **kwargs: records),
            '_projetar_switches_notificacoes': lambda rows: rows, 'can_operate_sentinel': lambda groups: False,
            'build_notifications': builder, '_notification_orphan_vpn_names': lambda rows: set(),
            'load_alertad_notifications': lambda *args, **kwargs: [],
            'load_access_review_notifications': lambda *args, **kwargs: [],
            'sort_notifications': self.center.sort_notifications,
            '_mapa_carregar_cache': lambda **kwargs: ({}, 0), '_mapa_refresh_esta_em_andamento': lambda: False,
            'decorate_with_read_state': lambda user, items: self.center.decorate_with_read_state(user, items, self.notice_path),
            'current_user': types.SimpleNamespace(get_id=lambda: username),
            'current_app': types.SimpleNamespace(logger=MagicMock()), 'ENV_CONFIG': {},
        }
        result = load_function('_notification_payload', namespace)()
        self.assertEqual(state, before)
        self.assertEqual(filtering.call_count, 7)
        return result, builder.call_args.args[0]

    def offline_snapshot(self):
        current = payload([dict(self.record, status='offline', packet_loss_percent=100)])
        publication = prepare_link_snapshot(current, self.now)
        self.snapshot = reader.prepare_snapshot(
            publication, [(*row, True) for row in publication.rows],
            [(*row[:2], row[22], _row_digest(row)) for row in publication.rows], current, self.now)

    def test_payload_filters_before_one_projection_and_never_opens_sql(self):
        self.load()
        records = [dict(self.record, regional='REG_A'), dict(self.record, regional='REG_B', nome='PRIVATE_DENIED')]
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            result, projected = self.notices(records)
        fetch.assert_not_called()
        project.assert_called_once_with(records[:1], audit_surface='notificacoes')
        self.assertEqual(projected['links'], records[:1])
        self.assertNotIn('PRIVATE_DENIED', repr(result))
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['notificacoes']['fontes'],
                         {'postgresql': 1, 'cache_local': 0})

    def test_stale_denied_and_empty_snapshots_do_not_consult_reader(self):
        self.load()
        for options in ({'fresh': False}, {'allowed': []}, {'records': []}):
            with patch.object(reader, 'project_records') as project:
                result, _ = self.notices(**options)
            project.assert_not_called()
            if options.get('fresh') is False:
                self.assertIn('links', result['stale_groups'])
                self.assertFalse(result['snapshot_fresh'])

    def test_newer_sql_online_removes_old_offline_alert_without_changing_metadata(self):
        self.load()
        record = dict(self.record, regional='REG_A', status='offline', packet_loss_percent=100,
                      coletado_em='2026-12-08T12:00:00Z', ultima_verificacao='2026-12-08T09:00:00',
                      provedor='manual', velocidade='1 Gbps', papel_link='backup')
        self.assertEqual(len(self.center.build_notifications({'links': [record]})), 1)
        result, projected = self.notices([record])
        self.assertEqual(result['notifications'], [])
        self.assertEqual(projected['links'][0]['status'], 'online')
        for field in ('provedor', 'velocidade', 'papel_link'):
            self.assertEqual(projected['links'][0][field], record[field])

    def test_newer_sql_offline_uses_existing_alert_rules_and_observation_clock(self):
        self.offline_snapshot()
        self.load()
        record = dict(self.record, regional='REG_A', coletado_em='2026-12-08T12:00:00Z',
                      ultima_verificacao='2026-12-08T09:00:00')
        result, projected = self.notices([record])
        self.assertEqual(projected['links'][0]['status'], 'offline')
        self.assertEqual(len(result['notifications']), 1)
        notice = result['notifications'][0]
        self.assertEqual(notice['type'], 'links')
        self.assertEqual(notice['severity'], 'critical')
        self.assertTrue(notice['url'].startswith('/links?'))
        self.assertEqual(notice['occurred_at'], '2026-12-08T10:00:00')

    def test_unconfirmed_protected_conflicting_newer_local_and_old_raw_evidence_stay_local(self):
        self.load()
        for changes in ({'status': 'offline'}, {'ativo': False}, {'em_manutencao': True},
                        {'coleta_status_confirmada': False, 'coletado_em': None},
                        {'coletado_em': '2026-12-08T13:30:00Z'},
                        {'coletado_em': '2026-12-08T12:00:00Z', 'sla_data': {'raw': True}},
                        {'fortigate_host': '192.0.2.99'}):
            record = dict(self.record, regional='REG_A', **changes)
            result, projected = self.notices([record])
            self.assertEqual(projected['links'], [record])
            expected = self.center.build_notifications({'links': [record]})
            self.assertEqual([item['id'] for item in result['notifications']], [item['id'] for item in expected])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['notificacoes']['fontes']['postgresql'], 0)

    def test_disabled_expired_and_failed_reader_do_not_drop_local_alerts(self):
        record = dict(self.record, regional='REG_A', status='offline', packet_loss_percent=100)
        for mode in ('disabled', 'expired', 'failed'):
            if mode != 'disabled':
                self.load()
            with patch.object(reader, 'monotonic', return_value=111), \
                    patch.object(reader, 'fetch_snapshot') as fetch:
                if mode == 'failed':
                    with patch.object(reader, 'project_records', side_effect=RuntimeError('PRIVATE')):
                        result, projected = self.notices([record])
                else:
                    result, projected = self.notices([record])
            fetch.assert_not_called()
            self.assertEqual(projected['links'], [record])
            self.assertEqual(len(result['notifications']), 1)

    def test_scoped_identity_order_and_shared_addresses_are_not_merged(self):
        self.load()
        records = [dict(self.record, regional='REG_A'), dict(self.record, regional='REG_B'),
                   dict(self.record, regional='REG_A', id='OTHER')]
        _, projected = self.notices(records, allowed=['REG_A', 'REG_B'])
        self.assertEqual(projected['links'], records)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['notificacoes']['fontes'],
                         {'postgresql': 1, 'cache_local': 2})

    def test_read_and_dismiss_state_are_stable_and_user_specific(self):
        record = dict(self.record, regional='REG_A', status='offline', packet_loss_percent=100)
        self.offline_snapshot()
        initial, _ = self.notices([record])
        notice_id = initial['notifications'][0]['id']
        self.center.mark_notifications_seen('user', [notice_id], self.notice_path)
        self.load()
        result, _ = self.notices([record])
        self.assertEqual(result['notifications'][0]['id'], notice_id)
        self.assertEqual(result['unread_count'], 0)
        self.center.dismiss_notifications('user', [notice_id], self.notice_path)
        self.assertEqual(self.notices([record])[0]['notifications'], [])
        self.assertEqual(self.notices([record], username='other')[0]['unread_count'], 1)

    def test_other_groups_alerts_and_freshness_are_unchanged(self):
        self.load()
        groups = {'aps': {'records': [{'nome': 'AP', 'regional': 'REG_A', 'status': 'offline'}], 'updated_at': 'stale'}}
        result, projected = self.notices(other_groups=groups)
        self.assertIn('aps', result['stale_groups'])
        self.assertEqual(projected['aps'], groups['aps']['records'])
        self.assertEqual([item['type'] for item in result['notifications']], ['aps'])

    def test_audit_reports_notifications_separately_without_sql_or_sensitive_details(self):
        self.load()
        self.notices()
        reader._publish_status('leitura_preparada', 1)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, \
                patch.object(reader, 'fetch_snapshot') as fetch, patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertEqual(result['leituras_observadas']['por_superficie']['notificacoes']['fontes']['postgresql'], 1)
        self.assertEqual(result['leituras_observadas']['fontes']['postgresql'], 0)
        self.assertNotIn('PRIVATE', output.getvalue())
        self.assertNotIn(self.record['ip'], output.getvalue())


class LinkNotificationsFixtureIsolationTest(unittest.TestCase):
    def test_all_link_notification_cases_pass_with_ambient_sql_only_bell(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / 'production-storage.json'
            required = Path(folder) / 'production-sql-only.json'
            config.write_text('{"backend":"postgresql"}', encoding='utf-8')
            required.write_text('{"version":1}', encoding='utf-8')
            original = config.read_bytes(), required.read_bytes()
            with patch.object(primary, 'CONFIG_PATH', config), \
                    patch.object(primary, 'REQUIRED_PATH', required), \
                    patch.object(primary.shadow, 'allowed_runtime', return_value=True), \
                    patch.object(primary, 'user_state', side_effect=AssertionError('No ambient SQL reads')) as read, \
                    patch.object(primary, 'record', side_effect=AssertionError('No ambient SQL writes')) as write:
                self.assertTrue(primary.enabled())
                suite = unittest.defaultTestLoader.loadTestsFromTestCase(LinkNotificationsReaderTest)
                result = unittest.TestResult()
                suite.run(result)
                self.assertTrue(result.wasSuccessful(), 'Notification fixture inherited host backend')
                self.assertEqual(result.testsRun, 10)
                read.assert_not_called()
                write.assert_not_called()
                self.assertTrue(primary.enabled())
            self.assertEqual((config.read_bytes(), required.read_bytes()), original)
            self.assertEqual(set(Path(folder).iterdir()), {config, required})


if __name__ == '__main__':
    unittest.main()
