from __future__ import annotations

import json
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from alertad.contracts import CheckpointAdvance, DirectoryLockoutState
from alertad.directory import DirectoryPermanentError, DirectoryTemporaryError, PowerShellADWSLookupClient
from alertad.event_source import WindowsEventLogSource
from alertad.lockouts import LockoutMonitor
from alertad.parsing import EventParseError, UnsupportedEventError, parse_windows_event
from alertad.persistence import CheckpointConflictError, EventStore
from alertad.rules import GroupMatcher
from alertad.worker import AlertWorker
from tests.test_worker import FakeResolver, FakeSource


SID = 'S-1-5-21-1000000000-2000000000-3000000000-1101'
NOW = datetime(2026, 11, 17, 12, tzinfo=timezone.utc)


def event_xml(event_id=4740, at=NOW, record=1, sid=SID):
    return f'''<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">
    <System><Provider Name="Microsoft-Windows-Security-Auditing"/>
    <EventID>{event_id}</EventID><EventRecordID>{record}</EventRecordID>
    <TimeCreated SystemTime="{at.isoformat()}"/><Channel>Security</Channel>
    <Computer>DC01.EXAMPLE.LOCAL</Computer></System>
    <EventData><Data Name="TargetUserName">synthetic.user</Data>
    <Data Name="TargetSid">{sid}</Data></EventData></Event>'''


class FakeLockoutReader:
    def __init__(self):
        self.calls = []
        self.result = DirectoryLockoutState(False, NOW, 'DC01.EXAMPLE.LOCAL')
        self.on_read = None

    def read_lockout(self, sid):
        self.calls.append(sid)
        if self.on_read:
            self.on_read()
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class LockoutWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.scope = self.root / 'scope.json'
        self.write_scope()
        self.store = EventStore(self.root / 'test.db')
        self.source = FakeSource([])
        self.reader = FakeLockoutReader()
        self.now = NOW
        self.build_worker()

    def write_scope(self, *, enabled=True):
        self.scope.write_text(json.dumps({
            'assinatura': 'AlertAD-Autenticacoes', 'contas': [
                {'SID': SID, 'SamAccountName': 'synthetic.user', 'Enabled': enabled},
                {'SID': SID[:-4] + '1102', 'SamAccountName': 'another.user', 'Enabled': True},
            ],
        }), encoding='utf-8')

    def build_worker(self):
        self.monitor = LockoutMonitor(self.store, self.reader, self.scope)
        self.worker = AlertWorker(
            source=self.source, store=self.store, resolver=FakeResolver(),
            matcher=GroupMatcher(), channels=(), lockouts=self.monitor,
            clock=lambda: self.now,
        )

    def ingest(self, xml):
        self.source.xml_items.append(xml)
        self.worker.ingest_available()

    def state(self):
        return self.store.get_lockout_state(SID)

    def kinds(self):
        with closing(sqlite3.connect(self.store.database_path)) as connection:
            return [r[0] for r in connection.execute('SELECT kind FROM lockout_history')]

    def test_boundary_and_restart_preserve_schedule_and_record_ad_confirmation(self):
        self.ingest(event_xml())
        self.now += timedelta(minutes=65) - timedelta(microseconds=1)
        self.worker.run_once()
        self.assertEqual([], self.reader.calls)
        self.store = EventStore(self.store.database_path)
        self.build_worker()
        self.now += timedelta(microseconds=1)
        self.worker.run_once()
        self.assertEqual([SID], self.reader.calls)
        self.assertEqual(0, self.state()['locked_out'])
        self.assertIsNone(self.state()['next_check_at_utc'])
        self.assertEqual(['4740', 'ad_unlocked'], self.kinds())

    def test_still_locked_rechecks_after_five_minutes_without_resetting_65(self):
        self.ingest(event_xml())
        self.reader.result = DirectoryLockoutState(True, NOW, 'DC01.EXAMPLE.LOCAL')
        self.now += timedelta(minutes=65)
        self.worker.run_once()
        self.assertEqual(1, self.state()['locked_out'])
        self.assertEqual((NOW + timedelta(minutes=70)).isoformat(), self.state()['next_check_at_utc'])
        self.now += timedelta(minutes=4)
        self.worker.run_once()
        self.assertEqual(1, len(self.reader.calls))
        self.reader.result = DirectoryLockoutState(False, NOW, 'DC01.EXAMPLE.LOCAL')
        self.now += timedelta(minutes=1)
        self.worker.run_once()
        self.assertEqual(0, self.state()['locked_out'])

    def test_directory_failure_keeps_last_state_and_survives_restart(self):
        self.ingest(event_xml())
        self.reader.result = DirectoryTemporaryError('private details')
        self.now += timedelta(minutes=65)
        self.worker.run_once()
        self.assertEqual(1, self.state()['locked_out'])
        self.assertEqual('ad_unavailable', self.state()['check_error'])
        self.store = EventStore(self.store.database_path)
        self.build_worker()
        self.now += timedelta(minutes=5)
        self.reader.result = DirectoryLockoutState(False, NOW, 'DC01.EXAMPLE.LOCAL')
        self.worker.run_once()
        self.assertEqual(0, self.state()['locked_out'])

    def test_three_checks_exhaust_budget_across_restart_without_inferring_unlock(self):
        self.ingest(event_xml())
        self.reader.result = DirectoryLockoutState(True, NOW, 'DC01.EXAMPLE.LOCAL')
        for minute in (65, 70, 75):
            self.now = NOW + timedelta(minutes=minute)
            self.worker.run_once()
            self.assertEqual(1, self.state()['locked_out'])
            self.store = EventStore(self.store.database_path)
            self.build_worker()
        self.assertEqual(3, len(self.reader.calls))
        self.assertIsNone(self.state()['next_check_at_utc'])
        self.assertEqual('lockout_checks_exhausted', self.state()['check_error'])
        self.now = NOW + timedelta(minutes=100)
        self.worker.run_once()
        self.assertEqual(3, len(self.reader.calls))
        self.assertNotIn('ad_unlocked', self.kinds())

    def test_unlock_on_last_extra_check_ends_schedule(self):
        self.ingest(event_xml())
        self.reader.result = DirectoryLockoutState(True, NOW, 'DC01.EXAMPLE.LOCAL')
        for minute in (65, 70):
            self.now = NOW + timedelta(minutes=minute)
            self.worker.run_once()
        self.reader.result = DirectoryLockoutState(False, NOW, 'DC01.EXAMPLE.LOCAL')
        self.now = NOW + timedelta(minutes=75)
        self.worker.run_once()
        self.assertEqual(3, len(self.reader.calls))
        self.assertEqual(0, self.state()['locked_out'])
        self.assertIsNone(self.state()['next_check_at_utc'])
        self.assertIsNone(self.state()['check_error'])

    def test_unavailable_directory_also_has_bounded_attempts(self):
        self.ingest(event_xml())
        self.reader.result = DirectoryTemporaryError('synthetic failure')
        for minute in (65, 70, 75, 80):
            self.now = NOW + timedelta(minutes=minute)
            self.worker.run_once()
        self.assertEqual(3, len(self.reader.calls))
        self.assertEqual(1, self.state()['locked_out'])
        self.assertEqual('ad_unavailable', self.state()['check_error'])
        self.assertIsNone(self.state()['next_check_at_utc'])

    def test_new_confirmed_lock_resets_exhausted_budget_but_duplicate_does_not(self):
        self.ingest(event_xml())
        self.reader.result = DirectoryLockoutState(True, NOW, 'DC01.EXAMPLE.LOCAL')
        for minute in (65, 70, 75):
            self.now = NOW + timedelta(minutes=minute)
            self.worker.run_once()
        self.ingest(event_xml())
        self.assertIsNone(self.state()['next_check_at_utc'])
        new_lock = NOW + timedelta(minutes=90)
        self.ingest(event_xml(at=new_lock, record=2))
        self.reader.result = DirectoryLockoutState(True, new_lock, 'DC01.EXAMPLE.LOCAL')
        for minute in (155, 160, 165, 170):
            self.now = NOW + timedelta(minutes=minute)
            self.worker.run_once()
        self.assertEqual(6, len(self.reader.calls))
        self.assertIsNone(self.state()['next_check_at_utc'])

    def test_new_lock_found_by_ad_starts_its_own_check_budget(self):
        self.ingest(event_xml())
        self.now = NOW + timedelta(minutes=65)
        new_lock = NOW + timedelta(minutes=60)
        self.reader.result = DirectoryLockoutState(True, new_lock, 'DC01.EXAMPLE.LOCAL')
        self.worker.run_once()
        for minute in (125, 130, 135, 140):
            self.now = NOW + timedelta(minutes=minute)
            self.worker.run_once()
        self.assertEqual(4, len(self.reader.calls))
        self.assertIsNone(self.state()['next_check_at_utc'])

    def test_explicit_unlock_cancels_check_and_old_events_do_not_reopen(self):
        self.ingest(event_xml())
        self.ingest(event_xml(4767, NOW + timedelta(minutes=10), 2))
        self.ingest(event_xml(4740, NOW, 3))
        self.now += timedelta(minutes=100)
        self.worker.run_once()
        self.assertEqual([], self.reader.calls)
        self.assertEqual(0, self.state()['locked_out'])

    def test_duplicate_does_not_postpone_and_delayed_unlock_does_not_close_new_lock(self):
        self.ingest(event_xml())
        self.ingest(event_xml())
        self.assertEqual(1, self.worker.metrics.events_duplicate)
        self.ingest(event_xml(4740, NOW + timedelta(minutes=20), 2))
        self.ingest(event_xml(4767, NOW + timedelta(minutes=10), 3))
        self.assertEqual(1, self.state()['locked_out'])
        self.assertEqual((NOW + timedelta(minutes=85)).isoformat(), self.state()['next_check_at_utc'])

    def test_old_query_result_cannot_overwrite_new_block(self):
        self.ingest(event_xml())
        self.now += timedelta(minutes=65)
        self.reader.on_read = lambda: self.ingest(event_xml(4740, self.now, 2))
        self.worker.run_maintenance()
        self.assertEqual(1, self.state()['locked_out'])
        self.assertEqual((NOW + timedelta(minutes=130)).isoformat(), self.state()['next_check_at_utc'])
        self.assertNotIn('ad_unlocked', self.kinds())

    def test_new_lock_reported_by_ad_reschedules_from_actual_lock_time(self):
        self.ingest(event_xml())
        self.now += timedelta(minutes=65)
        new_lock = NOW + timedelta(minutes=60)
        self.reader.result = DirectoryLockoutState(True, new_lock, 'DC01.EXAMPLE.LOCAL')
        self.worker.run_once()
        self.assertEqual((NOW + timedelta(minutes=125)).isoformat(), self.state()['next_check_at_utc'])

    def test_disabled_removed_and_other_accounts_are_not_queried(self):
        self.ingest(event_xml(sid=SID[:-4] + '9999'))
        self.assertIsNone(self.state())
        self.ingest(event_xml(record=2))
        self.write_scope(enabled=False)
        self.now += timedelta(minutes=65)
        self.worker.run_once()
        self.assertEqual([], self.reader.calls)
        self.assertIsNone(self.state()['next_check_at_utc'])
        self.assertIn('out_of_scope', self.kinds())

    def test_scope_failure_does_not_advance_checkpoint_or_infer_unlock(self):
        self.ingest(event_xml())
        before = self.store.get_checkpoint(self.source.source)
        self.scope.write_text('{', encoding='utf-8')
        self.source.xml_items.append(event_xml(4767, NOW, 2))
        self.now += timedelta(minutes=65)
        self.worker.run_once()
        self.assertEqual(before, self.store.get_checkpoint(self.source.source))
        self.assertEqual(1, self.state()['locked_out'])
        self.assertEqual([], self.reader.calls)

    def test_checkpoint_conflict_rolls_back_state_and_history(self):
        event = parse_windows_event(event_xml(), include_lockouts=True)
        self.ingest(event_xml(4767, NOW, 2))
        with self.assertRaises(CheckpointConflictError):
            self.store.add_lockout_event(event, checkpoint_advance=CheckpointAdvance(None, FakeSource.checkpoint(1)))
        self.assertEqual(['4767'], self.kinds())
        self.assertEqual(0, self.state()['locked_out'])

    def test_parser_requires_opt_in_and_valid_sid(self):
        with self.assertRaises(UnsupportedEventError):
            parse_windows_event(event_xml())
        for sid in ('-', 'S-1-0-0', 'bad-sid'):
            with self.subTest(sid=sid), self.assertRaises(EventParseError):
                parse_windows_event(event_xml(sid=sid), include_lockouts=True)
        source = WindowsEventLogSource(backend=object(), include_lockouts=True)
        self.assertIn('EventID=4740', source.xpath_query)
        self.assertIn('EventID=4767', source.xpath_query)
        self.assertNotIn('EventID=4740', WindowsEventLogSource(backend=object()).xpath_query)

    def test_v5_migration_preserves_checkpoint_and_is_idempotent(self):
        self.ingest(event_xml())
        checkpoint = self.store.get_checkpoint(self.source.source)
        with closing(sqlite3.connect(self.store.database_path)) as connection, connection:
            connection.execute('DROP TABLE account_lockouts')
            connection.execute('DROP TABLE lockout_history')
            connection.execute('PRAGMA user_version=5')
        for _ in range(2):
            store = EventStore(self.store.database_path)
            self.assertEqual(7, store.schema_version())
            self.assertEqual(checkpoint, store.get_checkpoint(self.source.source))

    def test_continuous_worker_also_checks_due_accounts(self):
        self.ingest(event_xml())
        self.now += timedelta(minutes=65)
        stop = threading.Event()
        self.reader.on_read = stop.set
        self.worker.run(stop)
        self.assertEqual(0, self.state()['locked_out'])
        self.assertEqual(0, self.store.status_counts()['scheduled_lockout_checks'])

    def test_cli_passes_scope_and_lockout_filter_to_worker(self):
        from alertad import cli

        settings = self.root / 'settings.json'
        settings.write_text(json.dumps({
            'poll_interval_seconds': 5, 'directory': {'enabled': True},
        }), encoding='utf-8')
        args = cli._build_parser().parse_args([
            'worker', str(self.root / 'dry.db'), '--settings', str(settings),
            '--account-scope', str(self.scope), '--dry-run', '--once',
        ])
        resolver = FakeResolver()
        resolver.client = self.reader
        source = FakeSource([event_xml(at=datetime.now(timezone.utc))])
        with patch.object(cli, 'WindowsEventLogSource', return_value=source) as factory, \
                patch.object(cli, '_directory_resolver', return_value=resolver), \
                patch.object(cli, 'configure_logging'):
            self.assertEqual(0, cli._run_worker(args))
        self.assertTrue(factory.call_args.kwargs['include_lockouts'])
        dry_store = EventStore(self.root / 'dry.db', database_mode='dry_run')
        self.assertEqual(1, dry_store.get_lockout_state(SID)['locked_out'])
        self.assertEqual(0, dry_store.status_counts()['pending'])


class LockoutDirectoryTests(unittest.TestCase):
    def test_direct_queries_bypass_cache_and_do_not_interpolate_sid(self):
        calls = []

        def run(command, **kwargs):
            calls.append((command, kwargs))
            return subprocess.CompletedProcess(command, 0, json.dumps({
                'status': 'resolved', 'locked_out': len(calls) == 1,
                'locked_at_utc': NOW.isoformat(), 'source_server': 'DC01.EXAMPLE.LOCAL',
            }), '')

        client = PowerShellADWSLookupClient(process_runner=run)
        self.assertTrue(client.read_lockout(SID).locked_out)
        self.assertFalse(client.read_lockout(SID).locked_out)
        self.assertEqual(2, len(calls))
        self.assertEqual('1', calls[0][1]['env']['ALERTAD_ADWS_CHECK_LOCKOUT'])
        self.assertNotIn(SID, ' '.join(calls[0][0]))

    def test_unknown_account_and_non_boolean_never_mean_unlocked(self):
        for response in ({'status': 'not_found'}, {'status': 'resolved', 'locked_out': 'false'}):
            with self.subTest(response=response):
                client = PowerShellADWSLookupClient(process_runner=lambda *a, **kw:
                    subprocess.CompletedProcess([], 0, json.dumps(response), ''))
                with self.assertRaises(DirectoryPermanentError):
                    client.read_lockout(SID)


if __name__ == '__main__':
    unittest.main()
