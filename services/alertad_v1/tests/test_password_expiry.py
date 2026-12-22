"""Validade de senhas com diretório e entregas sintéticos, sem Graph real."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from alertad.contracts import DirectoryPasswordExpiry
from alertad.directory import DirectoryPermanentError, DirectoryTemporaryError, PowerShellADWSLookupClient
from alertad.password_expiry import PasswordExpiryMonitor, expiry_view
from alertad.persistence import EventStore
from alertad.sentinel_read import SentinelAlertReader
from alertad.manual_refresh import request_refresh, refresh_status


SID = 'S-1-5-21-1000000000-2000000000-3000000000-1101'
NOW = datetime(2026, 11, 26, 15, tzinfo=timezone.utc)  # quinta-feira, meio-dia em Brasília
CHANNELS = ('teams:test-one', 'teams:test-two', 'email')


class Directory:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def read_password_expiry(self, sid):
        self.calls.append(sid)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class PasswordExpiryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = EventStore(Path(self.temp.name) / 'expiry.db')
        self.accounts = {SID: {'SID': SID, 'SamAccountName': 'svc.synthetic', 'Enabled': True}}
        self.store.sync_monitored_accounts(self.accounts.values())
        self.directory = Directory(DirectoryPasswordExpiry(NOW + timedelta(days=14), NOW - timedelta(days=76)))
        # Somente fila SQLite sintética: não são construídos clientes Graph.
        self.monitor = PasswordExpiryMonitor(self.store, self.directory, deliveries_enabled=True)

    def run_monitor(self, now=NOW):
        return self.monitor.run(self.accounts, now, CHANNELS)

    def deliveries(self):
        with closing(sqlite3.connect(self.store.database_path)) as connection:
            return connection.execute('''SELECT a.kind,d.channel,e.time_created_utc,e.alert_message
                FROM deliveries d JOIN events e USING(event_key)
                JOIN account_alerts a USING(event_key) ORDER BY e.time_created_utc,d.channel''').fetchall()

    def notices(self, now=NOW):
        return SentinelAlertReader(self.store.database_path).list_password_expiry_notices(now=now)

    def test_fortinet_access_exception_keeps_password_warnings_and_expiry(self):
        self.accounts[SID]['SamAccountName'] = 'Fortinet'
        self.store.sync_monitored_accounts(self.accounts.values())
        self.run_monitor()
        self.assertTrue(any(row[0] == 'password_expiring' for row in self.deliveries()))
        expired_at = NOW + timedelta(days=14)
        self.run_monitor(expired_at)
        self.assertTrue(any(row[0] == 'password_expired' for row in self.deliveries()))
        self.assertEqual('expired', self.notices(expired_at)[0].password_expiry['status'])

    def test_daily_query_and_notices_survive_restart_without_duplication(self):
        self.assertEqual(1, self.run_monitor())
        self.assertEqual(0, self.run_monitor(NOW + timedelta(hours=2)))
        self.store = EventStore(self.store.database_path)
        self.monitor = PasswordExpiryMonitor(self.store, self.directory, deliveries_enabled=True)
        self.assertEqual(0, self.run_monitor(NOW + timedelta(hours=3)))
        self.assertEqual([SID], self.directory.calls)
        self.assertEqual(['teams:test-one', 'teams:test-two'], [d[1] for d in self.deliveries()])
        self.assertEqual(1, len(self.notices()))

    def test_manual_refresh_confirms_reset_without_messages_or_duplicate_daily_query(self):
        self.directory.result = DirectoryPasswordExpiry(NOW-timedelta(days=4), NOW-timedelta(days=94))
        self.run_monitor()
        before = self.deliveries()
        self.assertEqual(1, len(self.notices()))
        self.directory.result = DirectoryPasswordExpiry(NOW+timedelta(days=90), NOW)
        request = request_refresh(self.store.database_path, now=NOW)
        self.assertEqual(request['id'], request_refresh(self.store.database_path, now=NOW)['id'])

        self.assertEqual(1, self.run_monitor())
        status = refresh_status(self.store.database_path, request['id'], now=NOW)
        self.assertEqual(('done', 1, 0), (status['status'], status['checked'], status['failed']))
        self.assertFalse(self.notices())
        self.assertEqual(before, self.deliveries())
        self.monitor = PasswordExpiryMonitor(self.store, self.directory, deliveries_enabled=True)
        self.assertEqual(0, self.run_monitor(NOW+timedelta(seconds=5)))
        self.assertEqual(2, len(self.directory.calls))
        self.assertEqual(before, self.deliveries())
        self.assertEqual(request['id'], request_refresh(self.store.database_path, now=NOW)['id'])

    def test_pending_manual_request_survives_worker_restart(self):
        self.run_monitor()
        request = request_refresh(self.store.database_path, now=NOW)
        self.monitor = PasswordExpiryMonitor(EventStore(self.store.database_path), self.directory, deliveries_enabled=True)
        before = self.deliveries()
        self.assertEqual(1, self.run_monitor(NOW+timedelta(seconds=5)))
        self.assertEqual('done', refresh_status(self.store.database_path, request['id'], now=NOW)['status'])
        self.assertEqual(before, self.deliveries())

    def test_manual_discovery_of_new_expiry_does_not_send_on_later_worker_cycles(self):
        self.run_monitor()
        before = self.deliveries()
        self.directory.result = DirectoryPasswordExpiry(NOW, NOW-timedelta(days=90))
        request_refresh(self.store.database_path, now=NOW)
        self.run_monitor()
        self.assertEqual(1, len(self.notices()))
        self.assertEqual(0, self.run_monitor(NOW+timedelta(minutes=1)))
        self.assertEqual(before, self.deliveries())
        self.assertEqual(1, self.run_monitor(NOW+timedelta(days=1)))
        self.assertGreater(len(self.deliveries()), len(before))

    def test_manual_failure_reports_partial_without_retrying_or_creating_deliveries(self):
        self.run_monitor()
        before = self.deliveries()
        self.directory.result = DirectoryTemporaryError('synthetic')
        request = request_refresh(self.store.database_path, now=NOW)
        self.run_monitor()
        status = refresh_status(self.store.database_path, request['id'], now=NOW)
        self.assertEqual(('partial', 1, 1), (status['status'], status['checked'], status['failed']))
        self.assertEqual(0, self.run_monitor())
        self.assertEqual(before, self.deliveries())
        self.assertEqual(2, len(self.directory.calls))

    def test_manual_unchanged_cycle_keeps_scheduled_expiry_notification(self):
        self.directory.result = DirectoryPasswordExpiry(NOW+timedelta(hours=2), NOW-timedelta(days=90))
        self.run_monitor()
        self.assertEqual([], self.deliveries())
        request_refresh(self.store.database_path, now=NOW)
        self.run_monitor()
        self.assertEqual([], self.deliveries())
        self.run_monitor(NOW+timedelta(hours=3))
        self.assertEqual(3, len(self.deliveries()))
        self.run_monitor(NOW+timedelta(hours=4))
        self.assertEqual(3, len(self.deliveries()))

    def test_manual_requests_require_recent_worker_and_expire_without_execution(self):
        with self.assertRaises(RuntimeError):
            request_refresh(self.store.database_path, now=NOW)
        self.run_monitor()
        request = request_refresh(self.store.database_path, now=NOW)
        later = NOW+timedelta(minutes=16)
        self.assertEqual('expired', refresh_status(self.store.database_path, request['id'], now=later)['status'])
        with self.assertRaises(RuntimeError):
            request_refresh(self.store.database_path, now=later)
        self.run_monitor(later)
        self.assertEqual(1, len(self.directory.calls))
        self.assertEqual('expired', refresh_status(self.store.database_path, request['id'], now=later)['status'])

    def test_14_7_3_2_1_day_warnings_are_teams_only(self):
        expiry = self.directory.result.expires_at_utc
        for remaining in range(14, 0, -1):
            at = expiry - timedelta(days=remaining)
            self.run_monitor(at)
            self.run_monitor(at + timedelta(minutes=5))
        deliveries = self.deliveries()
        self.assertEqual(10, len(deliveries))
        self.assertTrue(all(d[0] == 'password_expiring' and d[1].startswith('teams:') for d in deliveries))
        self.assertEqual(14, len(self.directory.calls))

    def test_expired_daily_teams_initial_email_and_friday_email_summaries(self):
        self.directory.result = DirectoryPasswordExpiry(NOW, NOW - timedelta(days=90))
        stable_id = None
        for day in range(9):  # quinta, sexta, ..., sexta seguinte
            at = NOW + timedelta(days=day)
            self.run_monitor(at)
            self.run_monitor(at)
            notice = self.notices(at)[0]
            if stable_id is None:
                stable_id = notice.notification_id
            self.assertEqual(stable_id, notice.notification_id)
            self.assertEqual(day, notice.password_expiry['expired_days'])
            self.assertTrue(notice.persistent)
        deliveries = self.deliveries()
        self.assertEqual(18, sum(d[1].startswith('teams:') for d in deliveries))
        self.assertEqual(1, sum(d[0] == 'password_expired' and d[1] == 'email' for d in deliveries))
        self.assertEqual(2, sum(d[0] == 'password_expired_summary' and d[1] == 'email' for d in deliveries))
        self.assertEqual((), SentinelAlertReader(self.store.database_path).list_recent())

    def test_friday_first_expiry_uses_one_summary_email_for_all_accounts(self):
        other = SID[:-4] + '1102'
        self.accounts[other] = {'SID': other, 'SamAccountName': 'admin.synthetic', 'Enabled': True}
        self.store.sync_monitored_accounts(self.accounts.values())
        friday = NOW + timedelta(days=1)
        self.directory.result = DirectoryPasswordExpiry(friday, NOW - timedelta(days=89))
        self.run_monitor(friday)
        self.run_monitor(friday + timedelta(hours=1))
        mail = [d for d in self.deliveries() if d[1] == 'email']
        self.assertEqual(1, len(mail))
        self.assertEqual('password_expired_summary', mail[0][0])
        self.assertIn('svc.synthetic', mail[0][3])
        self.assertIn('admin.synthetic', mail[0][3])
        self.assertEqual(4, sum(d[1].startswith('teams:') for d in self.deliveries()))

    def test_friday_without_expired_accounts_does_not_email(self):
        self.run_monitor(NOW + timedelta(days=1))
        self.assertEqual([], self.deliveries())

    def test_reset_removes_active_notice_and_rearms_the_new_password_cycle(self):
        self.directory.result = DirectoryPasswordExpiry(NOW, NOW - timedelta(days=90))
        self.run_monitor()
        old_id = self.notices()[0].notification_id
        self.directory.result = DirectoryPasswordExpiry(NOW + timedelta(days=90), NOW + timedelta(days=1))
        self.run_monitor(NOW + timedelta(days=1))
        self.assertEqual((), self.notices(NOW + timedelta(days=1)))
        self.run_monitor(NOW + timedelta(days=76))
        self.assertNotEqual(old_id, self.notices(NOW + timedelta(days=76))[0].notification_id)

    def test_exempt_and_change_required_states_do_not_become_expired(self):
        for index, result in enumerate((DirectoryPasswordExpiry(None, None, never_expires=True),
                                        DirectoryPasswordExpiry(None, None, must_change=True))):
            self.directory.result = result
            at = NOW + timedelta(days=index)
            self.run_monitor(at)
            self.assertEqual((), self.notices(at))
        self.assertEqual([], self.deliveries())

    def test_unavailable_query_keeps_last_notice_stale_without_new_deliveries(self):
        self.directory.result = DirectoryPasswordExpiry(NOW, NOW - timedelta(days=90))
        self.run_monitor()
        self.directory.result = DirectoryTemporaryError('synthetic_unavailable')
        friday = NOW + timedelta(days=1)
        self.assertEqual(1, self.run_monitor(friday))
        self.assertEqual(0, self.run_monitor(friday))
        self.assertTrue(self.notices(friday)[0].password_expiry['stale'])
        self.assertEqual(3, len(self.deliveries()))
        self.assertEqual(2, len(self.directory.calls))

    def test_brasilia_calendar_controls_daily_boundary(self):
        late_thursday = NOW.replace(hour=23)
        self.run_monitor(late_thursday)
        self.run_monitor(late_thursday + timedelta(hours=2))  # ainda quinta em Brasília
        self.assertEqual(1, len(self.directory.calls))
        self.run_monitor(late_thursday + timedelta(hours=5))
        self.assertEqual(2, len(self.directory.calls))

    def test_expiry_later_same_day_sends_at_expiry_without_second_ad_query(self):
        self.directory.result = DirectoryPasswordExpiry(NOW + timedelta(hours=2), NOW - timedelta(days=90))
        self.run_monitor()
        self.assertEqual([], self.deliveries())
        self.run_monitor(NOW + timedelta(hours=2))
        self.assertEqual(1, len(self.directory.calls))
        self.assertEqual(3, len(self.deliveries()))

    def test_out_of_scope_account_stops_notices_and_daily_messages(self):
        self.directory.result = DirectoryPasswordExpiry(NOW, NOW - timedelta(days=90))
        self.run_monitor()
        self.accounts = {}
        self.store.sync_monitored_accounts(())
        self.run_monitor(NOW + timedelta(days=1))
        self.assertEqual((), self.notices(NOW + timedelta(days=1)))
        self.assertEqual(3, len(self.deliveries()))

    def test_dry_run_persists_validity_without_outbound_queue(self):
        self.store = EventStore(Path(self.temp.name) / 'dry.db', database_mode='dry_run')
        self.store.sync_monitored_accounts(self.accounts.values())
        self.monitor = PasswordExpiryMonitor(self.store, self.directory, deliveries_enabled=True)
        self.run_monitor()
        self.assertEqual([], self.deliveries())
        self.assertEqual(1, len(self.notices()))

    def test_reader_is_read_only_and_reports_validity_in_accounts(self):
        self.run_monitor()
        before = self.store.database_path.read_bytes()
        account = SentinelAlertReader(self.store.database_path).list_accounts(now=NOW)[0]
        self.assertEqual(14, account['password_expiry']['days_remaining'])
        self.notices()
        self.assertEqual(before, self.store.database_path.read_bytes())

    def test_directory_reads_computed_expiry_and_validates_response(self):
        calls = []
        def process(command, **kwargs):
            calls.append(kwargs)
            return subprocess.CompletedProcess(command, 0, json.dumps(dict(status='resolved',
                expires_at_utc=NOW.isoformat(), password_last_set_utc=None,
                never_expires=False, must_change=False)), '')
        reader = PowerShellADWSLookupClient(process_runner=process)
        self.assertEqual(NOW, reader.read_password_expiry(SID).expires_at_utc)
        self.assertEqual('1', calls[0]['env']['ALERTAD_ADWS_CHECK_PASSWORD_EXPIRY'])
        self.assertEqual('0', calls[0]['env']['ALERTAD_ADWS_CHECK_LOCKOUT'])
        with self.assertRaises(DirectoryPermanentError):
            PowerShellADWSLookupClient(process_runner=lambda command, **kw:
                subprocess.CompletedProcess(command, 0, '{"status":"resolved"}', '')).read_password_expiry(SID)

    def test_worker_option_is_explicit_and_requires_account_scope(self):
        from alertad.cli import _build_parser, _run_worker
        parser = _build_parser()
        args = parser.parse_args(['worker', str(self.store.database_path),
                                  '--settings', 'synthetic.json', '--password-expiry'])
        self.assertTrue(args.password_expiry)
        with self.assertRaisesRegex(ValueError, 'account-scope'):
            _run_worker(args)

    def test_worker_maintenance_runs_daily_with_the_existing_scope(self):
        from alertad.lockouts import LockoutMonitor
        from alertad.rules import GroupMatcher
        from alertad.worker import AlertWorker
        from tests.test_worker import FakeResolver, FakeSource
        scope = Path(self.temp.name) / 'scope.json'
        scope.write_text(json.dumps({'assinatura': 'AlertAD-Autenticacoes',
            'contas': list(self.accounts.values())}), encoding='utf-8')
        monitor = LockoutMonitor(self.store, self.directory, scope)
        worker = AlertWorker(source=FakeSource([]), store=self.store,
            resolver=FakeResolver(), matcher=GroupMatcher(), channels=CHANNELS,
            clock=lambda: NOW, lockouts=monitor, password_expiry=self.monitor)
        self.assertEqual(1, worker.run_maintenance())
        self.assertEqual(0, worker.run_maintenance())
        self.assertEqual([SID], self.directory.calls)

    def test_delivery_generation_is_disabled_by_default_even_with_configured_channels(self):
        self.directory.result = DirectoryPasswordExpiry(NOW, NOW - timedelta(days=90))
        self.monitor = PasswordExpiryMonitor(self.store, self.directory)
        self.run_monitor()
        self.run_monitor(NOW + timedelta(days=1))
        self.assertEqual([], self.deliveries())
        self.assertEqual(1, len(self.notices(NOW + timedelta(days=1))))


if __name__ == '__main__':
    unittest.main()
