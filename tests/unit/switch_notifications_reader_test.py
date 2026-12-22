"""Scoped switch notifications keep existing alert evidence and per-user read state."""

from copy import deepcopy
from datetime import datetime
import importlib.util
import io
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_switch_reader as audit
from services import switch_reader as reader
from services.operational_switch_postgres import prepare_switch_snapshot
from tests.unit.operational_switch_catalog_test import regionals
from tests.unit import switch_reader_test as fixtures
from tests.unit.vpn_manager_only_test import load_function


ROOT = Path(__file__).resolve().parents[2]


class SwitchNotificationsReaderTest(unittest.TestCase):
    enable = fixtures.SwitchReaderTest.enable
    load = fixtures.SwitchReaderTest.load

    def setUp(self):
        fixtures.SwitchReaderTest.setUp(self)
        spec = importlib.util.spec_from_file_location('_switch_notice_fixture', ROOT / 'notification_center.py')
        self.center = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'config': types.SimpleNamespace(PROJECT_ROOT=self.config.parent)}):
            spec.loader.exec_module(self.center)
        self.notice_path = self.config.parent / 'notifications.json'

    def payload(self, records=None, *, fresh=True, allowed=None, username='user', other_groups=None):
        records = deepcopy(records if records is not None else [dict(self.record, regional='REG_TLSV_POA')])
        state = {'groups': {'switches': {'records': records, 'updated_at': 'fresh' if fresh else 'stale'},
                            **(other_groups or {})}}
        before = deepcopy(state)
        permitted = set(allowed if allowed is not None else ['REG_TLSV_POA'])
        filtering = MagicMock(side_effect=lambda rows, groups, **kwargs: [
            row for row in rows if row.get('regional') in permitted])
        builder = MagicMock(wraps=self.center.build_notifications)
        namespace = {'switch_reader': reader}
        load_function('_notification_current_switches', namespace)
        helper = load_function('_projetar_switches_notificacoes', namespace)
        projector = MagicMock(side_effect=helper)
        namespace.update({
            'load_operational_state': lambda: state, 'snapshot_is_fresh': lambda value: value == 'fresh',
            '_current_user_groups': lambda: ['synthetic'],
            '_available_regional_codes': lambda: ['REG_TLSV_POA', 'REG_SECOND', 'REG_DENIED'],
            'filter_records': filtering, '_reconcile_notification_servers': lambda records: records,
            'fortimanager_vpn_reader': types.SimpleNamespace(project_records=lambda records, **kwargs: records),
            '_projetar_switches_notificacoes': projector, 'can_operate_sentinel': lambda groups: False,
            'build_notifications': builder, '_notification_orphan_vpn_names': lambda records: set(),
            'load_alertad_notifications': lambda *args, **kwargs: [],
            'load_access_review_notifications': lambda *args, **kwargs: [],
            'sort_notifications': self.center.sort_notifications,
            '_mapa_carregar_cache': lambda **kwargs: ({}, 0),
            '_mapa_refresh_esta_em_andamento': lambda: False,
            'decorate_with_read_state': lambda user, items: self.center.decorate_with_read_state(user, items, self.notice_path),
            'current_user': types.SimpleNamespace(get_id=lambda: username),
            'current_app': types.SimpleNamespace(logger=MagicMock()), 'ENV_CONFIG': {},
        })
        function = load_function('_notification_payload', namespace)
        result = function()
        self.assertEqual(state, before)
        self.assertEqual(filtering.call_count, 7)
        return result, builder.call_args.args[0], projector

    def test_actual_payload_filters_before_projection_without_request_sql(self):
        self.load()
        records = [dict(self.record, regional='REG_TLSV_POA'),
                   dict(self.record, regional='REG_DENIED', hostid='999', host='PRIVATE_DENIED')]
        with patch.object(reader, 'fetch_snapshot') as fetch:
            result, projected, helper = self.payload(records)
        fetch.assert_not_called()
        helper.assert_called_once_with(records[:1])
        self.assertEqual(len(projected['switches']), 1)
        self.assertNotIn('PRIVATE_DENIED', repr(result))
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['notificacoes']['fontes'],
                         {'postgresql': 1, 'cache_local': 0})

    def test_stale_denied_and_empty_snapshots_never_consult_reader(self):
        self.load()
        for options in ({'fresh': False}, {'allowed': []}, {'records': []}):
            with self.subTest(options=options), patch.object(reader, '_batch_snapshot') as snapshot:
                result, _, helper = self.payload(**options)
            snapshot.assert_not_called()
            helper.assert_not_called()
            if options.get('fresh') is False:
                self.assertIn('switches', result['stale_groups'])

    def test_disabled_and_expired_reader_preserve_original_alerts(self):
        record = dict(self.record, regional='REG_TLSV_POA')
        expected = self.center.build_notifications({'switches': [record]})
        for expired in (False, True):
            if expired:
                self.load()
            with patch.object(reader, 'monotonic', return_value=111), patch.object(reader, 'fetch_snapshot') as fetch:
                result, projected, _ = self.payload([record])
            fetch.assert_not_called()
            self.assertEqual(projected['switches'], [record])
            self.assertEqual([n['id'] for n in result['notifications']], [n['id'] for n in expected])

    def test_newer_sql_evidence_reaches_existing_builder_without_metadata_changes(self):
        self.load()
        older = dict(self.record, regional='REG_TLSV_POA', status='online',
                     ultima_verificacao='2026-11-16T10:00:00', modelo='manual', firmware_version='local')
        result, projected, _ = self.payload([older])
        self.assertEqual(projected['switches'][0]['status'], self.record['status'])
        self.assertEqual(projected['switches'][0]['modelo'], 'manual')
        self.assertEqual(projected['switches'][0]['firmware_version'], 'local')
        self.assertEqual(len(result['notifications']), 1)
        self.assertEqual(result['notifications'][0]['severity'], 'critical')
        self.assertEqual(result['notifications'][0]['type'], 'switches')
        self.assertTrue(result['notifications'][0]['url'].startswith('/switches?'))

    def test_newer_sql_online_clears_old_offline_alert_through_existing_builder(self):
        sql_record = dict(self.record, status='online')
        publication = prepare_switch_snapshot({'Switch A': sql_record}, regionals(), self.now, True)
        self.snapshot = reader.prepare_snapshot(publication, [(*row, True) for row in publication.rows],
                                                (self.now, publication.digest), self.now)
        self.load()
        local = dict(self.record, regional='REG_TLSV_POA', status='offline', ultima_verificacao='2026-11-16T10:00:00')
        result, projected, _ = self.payload([local])
        self.assertEqual(projected['switches'][0]['status'], 'online')
        self.assertEqual(result['notifications'], [])

    def test_local_newer_warnings_and_diagnostics_are_never_relabelled(self):
        self.load()
        for changes in ({'ultima_verificacao': self.now.isoformat(), 'status': 'offline'},
                        {'warning_problemas': ['original-warning']},
                        {'ultima_verificacao': '2026-11-16T10:00:00', 'status_reason': 'original-reason'},
                        {'regional_zabbix': 'OTHER'}, {'hostid': '200'}):
            record = dict(self.record, regional='REG_TLSV_POA', **changes)
            with self.subTest(changes=changes):
                result, projected, _ = self.payload([record])
                self.assertEqual(projected['switches'], [record])
                expected = self.center.build_notifications({'switches': [record]})
                self.assertEqual([n['id'] for n in result['notifications']], [n['id'] for n in expected])

    def test_maintenance_remains_suppressed_and_protected(self):
        self.load()
        result, _, _ = self.payload([dict(self.record, regional='REG_TLSV_POA',
                                         status='maintenance', em_manutencao=True)])
        self.assertEqual(result['notifications'], [])
        counts = reader.read_audit_snapshot()['por_superficie']['notificacoes']
        self.assertEqual(counts['fontes'], {'postgresql': 0, 'cache_local': 1})
        self.assertEqual(counts['status_protegido_preservado'], 1)

    def test_grouping_keeps_original_order_and_does_not_share_regional_bindings(self):
        self.load()
        records = [dict(self.record, regional='REG_TLSV_POA'),
                   dict(self.record, regional='REG_SECOND', hostid='200'),
                   dict(self.record, regional='REG_TLSV_POA', hostid='300')]
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project:
            _, projected, _ = self.payload(records, allowed=['REG_TLSV_POA', 'REG_SECOND'])
        self.assertEqual(project.call_count, 2)
        project.assert_any_call([records[0], records[2]], audit_surface='notificacoes', regional_scope='REG_TLSV_POA')
        project.assert_any_call([records[1]], audit_surface='notificacoes', regional_scope='REG_SECOND')
        self.assertEqual(projected['switches'], records)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['notificacoes']['fontes'],
                         {'postgresql': 1, 'cache_local': 2})

    def test_read_and_dismiss_state_remain_per_user_with_stable_notification_identity(self):
        record = dict(self.record, regional='REG_TLSV_POA')
        initial, _, _ = self.payload([record])
        notice_id = initial['notifications'][0]['id']
        self.center.mark_notifications_seen('user', [notice_id], self.notice_path)
        self.load()
        result, _, _ = self.payload([record])
        self.assertEqual(result['notifications'][0]['id'], notice_id)
        self.assertEqual(result['unread_count'], 0)
        self.center.dismiss_notifications('user', [notice_id], self.notice_path)
        self.assertEqual(self.payload([record])[0]['notifications'], [])
        self.assertEqual(self.payload([record], username='other')[0]['unread_count'], 1)

    def test_other_group_alerts_and_freshness_are_unchanged(self):
        self.load()
        groups = {'links': {'records': [{'nome': 'Link', 'regional': 'REG_TLSV_POA', 'status': 'offline'}],
                            'updated_at': 'stale'}}
        result, projected, _ = self.payload(other_groups=groups)
        self.assertIn('links', result['stale_groups'])
        self.assertFalse(result['snapshot_fresh'])
        self.assertEqual(projected['links'], groups['links']['records'])
        self.assertEqual({n['type'] for n in result['notifications']}, {'switches', 'links'})

    def test_unknown_regional_format_is_preserved_without_reader_access(self):
        function = load_function('_projetar_switches_notificacoes', {'switch_reader': reader})
        records = [dict(self.record, regional=None), dict(self.record, regional=' REG_TLSV_POA')]
        with patch.object(reader, '_batch_snapshot') as snapshot:
            self.assertEqual(function(records), records)
        snapshot.assert_not_called()

    def test_audit_exports_only_separate_aggregate_counts_without_sql(self):
        self.load()
        self.payload()
        reader._publish_status('leitura_preparada', 1)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, \
                patch.object(reader, 'fetch_snapshot') as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertTrue(result['telemetria_disponivel'])
        self.assertEqual(result['leituras_observadas']['por_superficie']['notificacoes']['fontes']['postgresql'], 1)
        self.assertEqual(result['leituras_observadas']['fontes']['postgresql'], 0)
        self.assertNotIn(self.record['ip'], output.getvalue())


if __name__ == '__main__':
    unittest.main()
