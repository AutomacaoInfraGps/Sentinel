from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from itertools import permutations
from pathlib import Path

from alertad.contracts import CheckpointAdvance, DeliveryResult, DirectoryLockoutState
from alertad.formatting import format_alert_html
from alertad.lockouts import LockoutMonitor
from alertad.models import AccountNotification
from alertad.parsing import EventParseError, UnsupportedEventError, parse_windows_event
from alertad.persistence import CheckpointConflictError, EventStore
from alertad.rules import GroupMatcher
from alertad.sentinel_read import SentinelAlertReader
from alertad.worker import AlertWorker
from tests.test_worker import FakeResolver, FakeSource
from tests.test_lockouts import event_xml as lock_xml


SID = 'S-1-5-21-1000000000-2000000000-3000000000-1101'
NOW = datetime(2026, 11, 17, 15, tzinfo=timezone.utc)


def xml(event_id=4771, *, at=NOW, record=1, sid=SID, name='svc.test',
        domain='EXAMPLE', status='0x18', substatus='0x0', ip='10.0.0.1',
        source='dc01.example.local'):
    return f'''<Event><System><Provider Name="Microsoft-Windows-Security-Auditing"/>
        <EventID>{event_id}</EventID><EventRecordID>{record}</EventRecordID>
        <Computer>{source}</Computer><Channel>Security</Channel>
        <TimeCreated SystemTime="{at.isoformat()}"/></System><EventData>
        <Data Name="TargetUserSid">{sid or '-'}</Data>
        <Data Name="TargetUserName">{name}</Data><Data Name="TargetDomainName">{domain}</Data>
        <Data Name="Status">{status}</Data><Data Name="SubStatus">{substatus}</Data>
        <Data Name="IpAddress">{ip}</Data><Data Name="WorkstationName">WS01</Data>
        <Data Name="LogonType">3</Data><Data Name="AuthenticationPackageName">NTLM</Data>
        </EventData></Event>'''


class Reader:
    def read_lockout(self, sid):
        return DirectoryLockoutState(False, NOW, 'dc01.example.local')


class Notifier:
    def __init__(self):
        self.messages = []

    def send(self, event, message):
        self.messages.append((event, message))
        return DeliveryResult(True)


class AuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.scope = self.root / 'scope.json'
        self.inventory = {
            'assinatura': 'AlertAD-Autenticacoes',
            'dominioDns': 'example.local', 'dominioNetbios': 'EXAMPLE',
            'contas': [
                {'SID': SID, 'SamAccountName': 'svc.test', 'UserPrincipalName': 'svc.test@example.local', 'Enabled': True},
                {'SID': SID[:-4] + '1102', 'SamAccountName': 'idle.admin', 'Enabled': True},
                {'SID': SID[:-4] + '1103', 'SamAccountName': 'logistica01', 'Enabled': True},
                {'SID': SID[:-4] + '1104', 'SamAccountName': 'disabled.user', 'Enabled': False},
            ],
        }
        self.write_inventory()
        self.now = NOW
        self.store = EventStore(self.root / 'test.db')
        self.source = FakeSource([])
        self.notifier = Notifier()
        self.build_worker()

    def write_inventory(self):
        self.scope.write_text(json.dumps(self.inventory), encoding='utf-8')

    def build_worker(self):
        self.monitor = LockoutMonitor(self.store, Reader(), self.scope)
        self.worker = AlertWorker(source=self.source, store=self.store, resolver=FakeResolver(),
            matcher=GroupMatcher(), channels=('email',), notifiers={'email': self.notifier},
            lockouts=self.monitor, clock=lambda: self.now)

    def ingest(self, text):
        self.source.xml_items.append(text)
        self.worker.ingest_available()

    def alerts(self):
        return SentinelAlertReader(self.store.database_path).list_recent(limit=500)

    def history(self):
        return SentinelAlertReader(self.store.database_path).list_authentications()

    def account(self):
        return next(item for item in SentinelAlertReader(self.store.database_path).list_accounts(now=self.now)
                    if item['account_sid'] == SID)

    def test_fortinet_exempts_access_only_and_preserves_records_and_lockout(self):
        self.inventory['contas'][0]['SamAccountName'] = 'FoRtInEt'
        self.write_inventory()
        self.build_worker()
        for i in range(1, 5):
            self.ingest(xml(record=i, name='FoRtInEt'))
        self.assertEqual(4, len(self.history()))
        self.assertEqual([], list(self.alerts()))
        self.assertEqual([], self.store.pending_deliveries())
        self.assertEqual('normal', self.account()['severity'])
        self.assertTrue(self.account()['access_alerts_exempt'])
        self.assertEqual(4, self.account()['failure_events_today'])
        self.ingest(lock_xml(4740, NOW, 20, SID))
        self.assertIn('locked', [a.account_alert_kind for a in self.alerts()])
        self.assertEqual(1, self.account()['locked_out'])
        before = len(self.alerts())
        self.ingest(xml(record=21, name='FoRtInEt', ip='8.8.8.8'))
        self.assertEqual(before, len(self.alerts()))
        self.assertEqual(5, len(self.history()))

    def test_monthly_summary_uses_brasilia_and_keeps_empty_months_explicit(self):
        self.now = datetime(2026, 12, 1, 2, 30, tzinfo=timezone.utc)
        for i in range(1, 4):
            self.ingest(xml(at=self.now, record=i))
        report = SentinelAlertReader(self.store.database_path).monthly_summary(now=self.now)
        self.assertEqual('2026-11', report['months'][-1]['month'])
        self.assertEqual(2, report['months'][-1]['access'])
        self.assertEqual(6, len(report['months']))
        self.assertFalse(report['coverage_complete'])
        self.assertIsNotNone(report['first_event_at_utc'])

    def test_parser_all_five_ids_and_status_results(self):
        for event_id, status, outcome in (
            (4624, '0x0', 'success'), (4625, '0xc000006d', 'failure'),
            (4768, '0x0', 'success'), (4768, '0x12', 'failure'),
            (4776, '0X00000000', 'success'), (4776, '0xc000006a', 'failure'),
            (4771, '0x18', 'failure'), (4771, '0x19', 'negotiation'),
        ):
            with self.subTest(event_id=event_id, status=status):
                self.assertEqual(outcome, parse_windows_event(xml(event_id, status=status),
                                 include_authentication=True).outcome)
        with self.assertRaises(UnsupportedEventError):
            parse_windows_event(xml())
        for text in (xml(status='garbage'), xml(sid='invalid'), xml(4776, status='-'), xml(4771, status='-')):
            with self.assertRaises(EventParseError):
                parse_windows_event(text, include_authentication=True)

    def test_all_events_stored_and_complete_scope_includes_idle_accounts(self):
        for i, event_id in enumerate((4624, 4625, 4768, 4771, 4776), 1):
            self.ingest(xml(event_id, record=i, status='0x0' if event_id in {4624, 4768, 4776} else '0x18'))
        self.assertEqual(5, len(self.history()))
        self.assertEqual(5, self.account()['events_today'])
        self.assertEqual(3, self.account()['success_events_today'])
        accounts = SentinelAlertReader(self.store.database_path).list_accounts(now=self.now)
        self.assertEqual({'svc.test', 'idle.admin'}, {item['account_name'] for item in accounts})
        self.assertEqual(0, next(item for item in accounts if item['account_name'] == 'idle.admin')['events_today'])

    def test_thresholds_queue_messages_once_and_restart_preserves_counts(self):
        self.ingest(xml())
        self.assertEqual((), self.alerts())
        self.ingest(xml(record=2))
        self.assertEqual('warning', self.alerts()[0].severity)
        self.store = EventStore(self.store.database_path)
        self.build_worker()
        self.ingest(xml(record=3))
        self.ingest(xml(record=4))
        self.ingest(xml(record=4))
        self.assertEqual(2, len(self.alerts()))
        self.assertEqual(4, self.account()['failures_last_hour'])
        self.assertIsNone(self.account()['locked_out'])
        self.assertEqual(2, self.worker.dispatch_due())
        self.assertTrue(all(isinstance(event, AccountNotification) for event, _ in self.notifier.messages))
        self.assertEqual(0, self.worker.dispatch_due())

    def test_protocol_counts_are_not_added_and_success_does_not_erase_window(self):
        for record, event_id in enumerate((4771, 4625, 4776, 4771, 4625, 4776), 1):
            self.ingest(xml(event_id, record=record))
        self.assertEqual(2, self.account()['failures_last_hour'])
        self.assertEqual(1, len(self.alerts()))
        self.ingest(xml(4624, record=7, status='0x0'))
        self.assertEqual(2, self.account()['failures_last_hour'])
        self.ingest(xml(4771, record=8))
        self.assertEqual(3, self.account()['failures_last_hour'])
        self.assertEqual(2, len(self.alerts()))

    def test_alert_context_counts_failed_records_in_its_hour_without_changing_threshold(self):
        self.ingest(xml(at=NOW - timedelta(hours=1), record=1))
        self.ingest(xml(4624, record=2, status='0x0'))
        self.ingest(xml(4771, record=3))
        self.ingest(xml(4625, record=4))
        self.ingest(xml(4771, record=5))
        alert = self.alerts()[0]
        self.assertEqual('preventive', alert.account_alert_kind)
        self.assertEqual(SID, alert.account_sid)
        self.assertEqual(3, alert.failed_events_last_hour)
        self.assertEqual(2, self.account()['failures_last_hour'])
        self.now += timedelta(minutes=10)
        self.ingest(xml(4771, at=self.now, record=6))
        previous = next(item for item in self.alerts() if item.account_alert_kind == 'preventive')
        self.assertEqual(3, previous.failed_events_last_hour)
        self.assertEqual(4, self.alerts()[0].failed_events_last_hour)

    def test_window_boundary_and_expiration_rearm_threshold(self):
        self.ingest(xml())
        self.ingest(xml(record=2))
        self.ingest(xml(record=3))
        self.now += timedelta(hours=1)
        self.assertEqual(0, self.account()['failures_last_hour'])
        self.ingest(xml(record=4, at=self.now))
        self.ingest(xml(record=5, at=self.now))
        self.assertEqual(3, len(self.alerts()))
        self.assertEqual('warning', self.account()['severity'])

    def test_partial_expiration_rearms_even_if_last_event_is_within_window(self):
        self.ingest(xml())
        self.now += timedelta(minutes=30)
        self.ingest(xml(record=2, at=self.now))
        self.ingest(xml(record=3, at=self.now))
        self.now += timedelta(minutes=31)
        self.ingest(xml(record=4, at=self.now))
        self.assertEqual(3, self.account()['failures_last_hour'])
        self.assertEqual(3, len(self.alerts()))

    def test_no_sid_uses_unique_inventory_alias_and_domain_checks(self):
        self.ingest(xml(sid=None, domain='-', record=1))
        self.ingest(xml(4776, sid='S-1-0-0', domain='-', record=2))
        self.ingest(xml(4625, sid=None, record=3))
        self.ingest(xml(4625, sid=None, domain='OTHER', record=4))
        self.ingest(xml(4776, sid=None, domain='-', source='dc01.other.local', record=5))
        self.ingest(xml(4625, sid=None, domain='-', record=6))
        self.ingest(xml(sid=SID[:-4] + '9999', record=7))
        self.assertEqual(3, len(self.history()))
        self.assertEqual(4, self.worker.metrics.events_filtered)

    def test_upn_and_qualified_names_case_insensitive_and_ambiguous_alias_rejected(self):
        self.ingest(xml(4625, sid=None, name='SVC.TEST@EXAMPLE.LOCAL', domain='-', record=1))
        self.ingest(xml(4625, sid=None, name='EXAMPLE\\SVC.TEST', domain='-', record=2))
        self.assertEqual(2, len(self.history()))
        self.inventory['contas'].append({'SID': SID[:-4] + '1105', 'SamAccountName': 'svc.test', 'Enabled': True})
        self.write_inventory()
        self.ingest(xml(4625, sid=None, record=3))
        self.assertEqual(2, len(self.history()))

    def test_scope_changes_and_invalid_scope_do_not_lose_events(self):
        self.scope.write_text('{', encoding='utf-8')
        self.ingest(xml())
        self.assertIsNone(self.store.get_checkpoint(self.source.source))
        self.write_inventory()
        self.worker.ingest_available()
        self.assertEqual(1, len(self.history()))
        self.inventory['contas'][0]['Enabled'] = False
        self.write_inventory()
        self.ingest(xml(record=2))
        self.assertEqual(1, len(self.history()))
        self.assertEqual(1, len(SentinelAlertReader(self.store.database_path).list_accounts(now=self.now)))

    def test_lockout_events_and_post_lockout_attempts_and_ad_unlock_use_existing_queue(self):
        self.ingest(lock_xml(4740, NOW, 1, SID))
        self.now += timedelta(minutes=1)
        self.ingest(xml(at=self.now, record=2, status='0x12'))
        self.ingest(xml(at=self.now, record=3, status='0x12'))
        self.assertEqual(2, self.account()['after_lockout_events_today'])
        self.assertEqual(1, sum(alert.title == 'Tentativa após bloqueio registrado' for alert in self.alerts()))
        self.now = NOW + timedelta(minutes=65)
        self.worker.run_maintenance()
        self.assertEqual(0, self.account()['locked_out'])
        notice = next(alert for alert in self.alerts() if alert.title.startswith('Desbloqueio confirmado'))
        self.assertEqual(0, notice.event_id)
        self.assertIn('instante e causa', notice.message)
        self.assertTrue(all(alert.action == 'authentication' for alert in self.alerts()))
        self.assertTrue(all(not alert.group_name for alert in self.alerts()))
        history = SentinelAlertReader(self.store.database_path).list_lockout_history(account_sid=SID)
        self.assertEqual({'4740', 'ad_unlocked'}, {row['kind'] for row in history})
        EventStore(self.store.database_path)

    def test_explicit_locked_status_is_evidence_but_kerberos_revoked_is_not(self):
        self.ingest(xml(4625, record=1, status='0xc000006d', substatus='0xC0000234'))
        self.ingest(xml(4771, record=2, status='0x12'))
        by_id = {row['event_id']: row for row in self.history()}
        self.assertEqual(1, by_id[4625]['after_lockout'])
        self.assertEqual(0, by_id[4771]['after_lockout'])
        self.assertIsNone(self.account()['locked_out'])

    def test_delayed_lock_and_unlock_reconcile_already_collected_attempts(self):
        self.ingest(xml(at=NOW - timedelta(minutes=5), record=1))
        self.ingest(xml(record=2))
        self.assertEqual(0, self.account()['after_lockout_events_today'])
        self.ingest(lock_xml(4740, NOW - timedelta(minutes=10), 3, SID))
        self.assertEqual(2, self.account()['after_lockout_events_today'])
        self.ingest(lock_xml(4767, NOW - timedelta(minutes=1), 4, SID))
        self.assertEqual(1, self.account()['after_lockout_events_today'])
        self.assertEqual(0, self.account()['locked_out'])

    def test_new_source_query_enables_all_seven_events_together(self):
        from alertad.event_source import WindowsEventLogSource
        from alertad.cli import _build_parser
        source = WindowsEventLogSource(backend=object(), include_authentication=True, include_lockouts=True)
        for event_id in (4624, 4625, 4740, 4767, 4768, 4771, 4776):
            self.assertIn(f'EventID={event_id}', source.xpath_query)
        for command in ('accounts', 'authentications', 'lockouts'):
            args = _build_parser().parse_args([command, str(self.store.database_path), '--limit', '50'])
            self.assertEqual(50, args.limit)

    def test_negotiation_is_not_counted_as_failure(self):
        for record in range(1, 5):
            self.ingest(xml(record=record, status='0x19'))
        self.assertEqual(0, self.account()['failures_last_hour'])
        self.assertEqual((), self.alerts())

    def test_public_origin_signal_and_ipv4_mapped_ipv6_and_alert_suppression(self):
        for record, address in enumerate(('::ffff:8.8.8.8', '8.8.8.8', '10.0.0.1', '10.0.0.2'), 1):
            self.ingest(xml(4624, record=record, status='0x0', ip=address))
        self.assertEqual(1, sum(alert.title == 'Autenticação com origem pública' for alert in self.alerts()))
        self.assertIn('origem_publica', self.account()['signals'])
        self.assertEqual('normal', self.account()['severity'])
        self.assertIn('8.8.8.8', {row['ip_address'] for row in self.history()})

    def test_multiple_origins_and_bad_ip_do_not_imply_external_attack(self):
        for record, address in enumerate(('10.0.0.1', '10.0.0.2', '10.0.0.3', 'invalid'), 1):
            self.ingest(xml(record=record, ip=address))
        self.assertIn('multiplas_origens', self.account()['signals'])
        self.assertNotIn('origem_publica', self.account()['signals'])
        self.assertIsNone(next(row for row in self.history() if row['event_record_id'] == 4)['ip_address'])

    def test_late_events_in_current_window_recalculate_alerts_without_regressing_state(self):
        self.ingest(xml(at=NOW - timedelta(minutes=20), record=1))
        self.ingest(xml(record=2))
        self.ingest(xml(at=NOW - timedelta(minutes=10), record=3))
        self.assertEqual(2, len(self.alerts()))
        self.assertEqual(3, self.account()['failures_last_hour'])
        self.assertEqual('critical', self.account()['severity'])

    def test_newest_oldest_middle_alerts_once_even_after_delivery_restart_and_replay(self):
        events = [xml(at=NOW, record=3),
                  xml(at=NOW - timedelta(minutes=20), record=1),
                  xml(at=NOW - timedelta(minutes=10), record=2)]
        for index, event in enumerate(events):
            self.ingest(event)
            self.assertEqual(0 if index == 0 else 1, self.worker.dispatch_due())
        self.assertEqual(3, self.account()['failures_last_hour'])
        self.assertEqual('critical', self.account()['severity'])
        alerts = self.alerts()
        self.assertEqual({'preventive', 'critical'}, {a.account_alert_kind for a in alerts})
        self.assertEqual(2, len(alerts))
        self.assertEqual({NOW.isoformat()}, {a.occurred_at_utc for a in alerts})
        critical = next(a for a in alerts if a.account_alert_kind == 'critical')
        self.assertEqual(3, critical.failed_events_last_hour)
        original_ids = {a.notification_id for a in alerts}
        self.assertEqual(2, len(self.notifier.messages))

        self.store = EventStore(self.store.database_path)
        self.build_worker()
        for event in events:
            self.ingest(event)
        # Uma quarta falha distinta na mesma janela não repete o nível crítico.
        self.ingest(xml(at=NOW - timedelta(minutes=5), record=4))
        self.assertEqual(4, self.account()['failures_last_hour'])
        self.assertEqual(0, self.worker.dispatch_due())
        self.assertEqual(original_ids, {a.notification_id for a in self.alerts()})
        self.assertEqual(2, len(self.notifier.messages))
        with closing(sqlite3.connect(self.store.database_path)) as connection:
            self.assertEqual((NOW.isoformat(), 3), connection.execute(
                'SELECT evaluated_at_utc, level FROM authentication_state WHERE account_sid=?',
                (SID,)).fetchone())
            self.assertEqual([('sent', 2)], connection.execute(
                'SELECT status, COUNT(*) FROM deliveries GROUP BY status').fetchall())

    def test_all_arrival_orders_reach_thresholds_with_one_alert_per_level(self):
        for index, order in enumerate(permutations((20, 10, 0))):
            with self.subTest(order=order):
                self.store = EventStore(self.root / f'order-{index}.db')
                self.source = FakeSource([])
                self.notifier = Notifier()
                self.build_worker()
                last_evaluation = None
                for record, minutes in enumerate(order, 1):
                    self.ingest(xml(at=NOW - timedelta(minutes=minutes), record=record))
                    with closing(sqlite3.connect(self.store.database_path)) as connection:
                        evaluation = connection.execute(
                            'SELECT evaluated_at_utc FROM authentication_state WHERE account_sid=?',
                            (SID,)).fetchone()[0]
                    if last_evaluation is not None:
                        self.assertGreaterEqual(evaluation, last_evaluation)
                    last_evaluation = evaluation
                self.assertEqual(3, self.account()['failures_last_hour'])
                self.assertEqual('critical', self.account()['severity'])
                self.assertEqual(['critical', 'preventive'], sorted(
                    a.account_alert_kind for a in self.alerts()))
                self.assertEqual(2, self.worker.dispatch_due())
                self.assertEqual(0, self.worker.dispatch_due())

    def test_events_outside_current_window_do_not_change_state_or_trigger_alerts(self):
        self.ingest(xml(record=1))
        self.ingest(xml(at=NOW - timedelta(hours=1, seconds=1), record=2))
        self.ingest(xml(at=NOW - timedelta(hours=1), record=3))
        self.assertEqual(3, len(self.history()))
        self.assertEqual(1, self.account()['failures_last_hour'])
        self.assertEqual((), self.alerts())
        with closing(sqlite3.connect(self.store.database_path)) as connection:
            self.assertEqual((NOW.isoformat(), 1), connection.execute(
                'SELECT evaluated_at_utc, level FROM authentication_state WHERE account_sid=?',
                (SID,)).fetchone())
        self.ingest(xml(at=NOW - timedelta(minutes=10), record=4))
        self.assertEqual(2, self.account()['failures_last_hour'])
        self.assertEqual(['preventive'], [a.account_alert_kind for a in self.alerts()])

    def test_out_of_order_thresholds_keep_maximum_per_protocol(self):
        for record, (event_id, minutes) in enumerate(
            ((4771, 0), (4625, 20), (4776, 15), (4771, 10), (4625, 5), (4771, 1)), 1
        ):
            self.ingest(xml(event_id, at=NOW - timedelta(minutes=minutes), record=record))
        self.assertEqual(6, len(self.history()))
        self.assertEqual(3, self.account()['failures_last_hour'])
        self.assertEqual(['critical', 'preventive'], sorted(
            a.account_alert_kind for a in self.alerts()))

    def test_checkpoint_conflict_rolls_back_authentication_and_alerts(self):
        self.ingest(xml())
        self.ingest(xml(record=2))
        event = parse_windows_event(xml(record=3), include_authentication=True)
        with self.assertRaises(CheckpointConflictError):
            self.store.add_authentication_event(event, account_sid=SID, account_name='svc.test',
                channels=('email',), checkpoint_advance=CheckpointAdvance(None, FakeSource.checkpoint(1)), now=NOW)
        self.assertEqual(2, len(self.history()))
        self.assertEqual(1, len(self.alerts()))

    def test_dry_run_records_alerts_without_delivery(self):
        self.store = EventStore(self.root / 'dry.db', database_mode='dry_run')
        self.monitor = LockoutMonitor(self.store, Reader(), self.scope)
        self.worker = AlertWorker(source=self.source, store=self.store, resolver=FakeResolver(),
            matcher=GroupMatcher(), channels=('email',), lockouts=self.monitor, dry_run=True,
            clock=lambda: self.now)
        for record in range(1, 4):
            self.ingest(xml(record=record))
        self.assertEqual(2, len(self.alerts()))
        self.assertEqual(0, self.store.status_counts()['pending'])
        self.assertEqual(0, self.worker.dispatch_due())

    def test_future_events_quarantined_and_pagination_is_read_only(self):
        self.ingest(xml(at=NOW + timedelta(minutes=6)))
        self.assertEqual(1, self.worker.metrics.events_invalid)
        for record in range(2, 5):
            self.ingest(xml(record=record))
        reader = SentinelAlertReader(self.store.database_path)
        before = self.store.database_path.read_bytes()
        self.assertEqual(1, len(reader.list_authentications(limit=1, offset=1)))
        self.assertEqual((), reader.list_authentications(account_sid='missing'))
        self.assertEqual(1, len(reader.list_accounts(now=self.now, limit=1, offset=1)))
        self.assertEqual(before, self.store.database_path.read_bytes())
        with self.assertRaises(ValueError):
            reader.list_authentications(offset=-1)

    def test_v6_migration_preserves_existing_history_and_checkpoint(self):
        self.ingest(xml())
        checkpoint = self.store.get_checkpoint(self.source.source)
        with closing(sqlite3.connect(self.store.database_path)) as connection, connection:
            for table in ('authentication_events', 'authentication_state', 'account_alerts', 'monitored_accounts'):
                connection.execute(f'DROP TABLE {table}')
            connection.execute('PRAGMA user_version=6')
        self.store = EventStore(self.store.database_path)
        self.assertEqual(7, self.store.schema_version())
        self.assertEqual(checkpoint, self.store.get_checkpoint(self.source.source))
        self.assertEqual([], self.store.pending_deliveries())

    def test_authentication_html_does_not_describe_a_group_change_and_escapes_markup(self):
        message = 'SENTINEL | MONITORAMENTO DE CONTAS PRIVILEGIADAS\nConta: <script>\nAviso'
        html = format_alert_html(message)
        self.assertIn('&lt;script&gt;', html)
        self.assertNotIn('Movimentação', html)


if __name__ == '__main__':
    unittest.main()
