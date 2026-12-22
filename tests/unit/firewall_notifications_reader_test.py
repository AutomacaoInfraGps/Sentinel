"""Notification validation preserves scoped firewall evidence and existing alert rules."""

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

from scripts.database import audit_firewall_reader as audit
from services import firewall_reader as reader
from tests.unit import firewall_reader_test as fixtures
from tests.unit.vpn_manager_only_test import load_function


ROOT = Path(__file__).resolve().parents[2]


class FirewallNotificationsReaderTest(unittest.TestCase):
    prepare = fixtures.FirewallReaderTest.prepare
    enable = fixtures.FirewallReaderTest.enable
    load = fixtures.FirewallReaderTest.load

    def setUp(self):
        fixtures.FirewallReaderTest.setUp(self)
        spec = importlib.util.spec_from_file_location('_firewall_notice_fixture', ROOT / 'notification_center.py')
        self.center = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'config': types.SimpleNamespace(PROJECT_ROOT=self.config.parent)}):
            spec.loader.exec_module(self.center)
        self.notice_path = self.config.parent / 'notifications.json'

    def notices(self, records=None, *, fresh=True, allowed=None, username='user', other_groups=None):
        records = deepcopy([dict(self.record, regional='REG_PRIVATE')] if records is None else records)
        state = {'groups': {'firewalls': {'records': records, 'updated_at': 'fresh' if fresh else 'stale'},
                            **(other_groups or {})}}
        before = deepcopy(state)
        permitted = set(['REG_PRIVATE'] if allowed is None else allowed)
        filtering = MagicMock(side_effect=lambda rows, groups, **kwargs: [
            row for row in rows if row.get('regional') in permitted])
        builder = MagicMock(wraps=self.center.build_notifications)
        namespace = {
            'load_operational_state': lambda: state, 'snapshot_is_fresh': lambda stamp: stamp == 'fresh',
            '_current_user_groups': lambda: ['synthetic'],
            '_available_regional_codes': lambda: ['REG_PRIVATE', 'REG_DENIED'],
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

    def test_scope_precedes_one_memory_projection_without_sql_or_source_mutation(self):
        self.load()
        records = [dict(self.record, regional='REG_PRIVATE'),
                   dict(self.record, regional='REG_DENIED', nome='DENIED_NAME')]
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            result, projected = self.notices(records)
        fetch.assert_not_called()
        project.assert_called_once_with(records[:1], operational=True, audit_surface='notificacoes')
        self.assertEqual(projected['firewalls'], records[:1])
        self.assertNotIn('DENIED_NAME', repr(result))
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['notificacoes']['fontes'],
                         {'postgresql': 1, 'cache_local': 0})

    def test_stale_denied_and_empty_groups_do_not_consult_reader(self):
        self.load()
        for options in ({'fresh': False}, {'allowed': []}, {'records': []}):
            with patch.object(reader, 'project_records') as project:
                result, _ = self.notices(**options)
            project.assert_not_called()
            if options.get('fresh') is False:
                self.assertIn('firewalls', result['stale_groups'])
                self.assertFalse(result['snapshot_fresh'])

    def test_deadline_thresholds_unknown_expiry_and_previous_evidence_preserve_alerts(self):
        for days, expiry, previous in ((-1, '2026-12-07', False), (0, '2026-12-08', False),
                                       (1, '2026-12-09', False), (60, '2027-02-06', False),
                                       (61, '2027-02-07', False), (0, None, False),
                                       (0, '2026-12-08', True)):
            with self.subTest(days=days, expiry=expiry, previous=previous):
                self.record['licencas'][0].update(
                    dias_restantes=days, expiracao=expiry, dados_anteriores=previous,
                    ultima_coleta_valida='2026-12-01T10:00:00-03:00' if previous else None)
                self.prepare()
                self.load()
                record = dict(self.record, regional='REG_PRIVATE', changed_at='2026-12-08T13:59:00')
                result, projected = self.notices([record])
                self.assertEqual(projected['firewalls'], [record])
                expected = self.center.build_notifications({'firewalls': [record]})
                self.assertEqual(result['notifications'], [dict(item, read=False) for item in expected])
                self.assertEqual(projected['firewalls'][0]['licencas'], record['licencas'])

    def test_availability_protection_and_identity_conflicts_remain_local(self):
        self.load()
        for changes in ({'ativo': False}, {'em_manutencao': True}, {'status': 'maintenance'},
                        {'status_disponibilidade': 'offline'}, {'status_disponibilidade': 'inativo'},
                        {'serial': 'OTHER'}, {'codigo_regional': 'REG_DENIED'},
                        {'ultima_verificacao': '2026-12-08T13:58:00'},
                        {'ultima_verificacao': '2026-12-08T14:00:00'}, {'firmware': 'OTHER'}):
            record = dict(self.record, regional='REG_PRIVATE', **changes)
            result, projected = self.notices([record])
            self.assertEqual(projected['firewalls'], [record])
            expected = self.center.build_notifications({'firewalls': [record]})
            self.assertEqual(result['notifications'], [dict(item, read=False) for item in expected])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['notificacoes']['fontes']['postgresql'], 0)

    def test_concordant_offline_evidence_retains_availability_alert_and_collection_clock(self):
        self.record.update(status='offline', status_disponibilidade='offline')
        self.prepare()
        self.load()
        result, projected = self.notices()
        self.assertEqual([item['type'] for item in result['notifications']], ['firewalls'])
        self.assertEqual(result['notifications'][0]['occurred_at'], self.record['ultima_verificacao'])
        self.assertEqual(projected['firewalls'][0]['status'], 'offline')
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['notificacoes']['fontes']['postgresql'], 1)

    def test_derived_operational_warning_is_validated_without_rewriting_raw_status(self):
        self.record['status'] = 'online'
        self.prepare()
        self.load()
        result, projected = self.notices([dict(self.record, regional='REG_PRIVATE', status='warning')])
        self.assertEqual(projected['firewalls'][0]['status'], 'warning')
        self.assertEqual(result['notifications'][0]['type'], 'firewall_license_critical')
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['notificacoes']['fontes']['postgresql'], 1)

    def test_disabled_expired_and_failed_reader_keep_local_alerts(self):
        for mode in ('disabled', 'expired', 'failed'):
            self.load()
            if mode == 'disabled':
                self.config.write_text('{"enabled":false}')
            with patch.object(reader, 'monotonic', return_value=111 if mode == 'expired' else 100), \
                    patch.object(reader, 'fetch_snapshot') as fetch:
                if mode == 'failed':
                    with patch.object(reader, 'project_records', side_effect=RuntimeError('SECRET')):
                        result, projected = self.notices()
                else:
                    result, projected = self.notices()
            fetch.assert_not_called()
            self.assertEqual(projected['firewalls'], [dict(self.record, regional='REG_PRIVATE')])
            self.assertEqual(len(result['notifications']), 1)

    def test_read_dismiss_and_other_user_state_are_stable_after_validation(self):
        initial, _ = self.notices()
        notice_id = initial['notifications'][0]['id']
        self.center.mark_notifications_seen('user', [notice_id], self.notice_path)
        self.load()
        result, _ = self.notices()
        self.assertEqual(result['notifications'][0]['id'], notice_id)
        self.assertEqual(result['unread_count'], 0)
        self.center.dismiss_notifications('user', [notice_id], self.notice_path)
        self.assertEqual(self.notices()[0]['notifications'], [])
        self.assertEqual(self.notices(username='other')[0]['unread_count'], 1)

    def test_other_groups_and_freshness_are_unchanged(self):
        self.load()
        groups = {'aps': {'records': [{'nome': 'AP', 'regional': 'REG_PRIVATE', 'status': 'offline'}],
                          'updated_at': 'stale'}}
        result, projected = self.notices(other_groups=groups)
        self.assertIn('aps', result['stale_groups'])
        self.assertEqual(projected['aps'], groups['aps']['records'])
        self.assertIn('aps', [item['type'] for item in result['notifications']])

    def test_audit_reports_only_aggregate_notification_validation_without_sql(self):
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
        for sensitive in ('PRIVATE', 'SECRET', self.record['ip']):
            self.assertNotIn(sensitive, output.getvalue())


if __name__ == '__main__':
    unittest.main()
