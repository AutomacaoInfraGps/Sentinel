from datetime import timedelta
import json
from pathlib import Path
import tempfile
import unittest

from alertad_v2.directory_tasks import DirectoryTasks, PasswordFacts, LockoutFacts, DirectoryUnavailable
from tests.test_capture_journal import NOW


class Reader:
    def __init__(self):
        self.calls = []
        self.password = PasswordFacts(NOW + timedelta(days=14), NOW - timedelta(days=76))
        self.locked = True
        self.failed = False

    def read_password(self, account):
        self.calls.append(('password', account))
        if self.failed:
            raise DirectoryUnavailable('synthetic unavailable')
        return self.password

    def read_lockout(self, account):
        self.calls.append(('lockout', account))
        return LockoutFacts(self.locked)


class DirectoryTests(unittest.TestCase):
    def test_daily_summary_excludes_under_seven_days_and_renewed_accounts(self):
        self.store.sync_accounts(('service-a','service-b','service-c'))
        facts={account:PasswordFacts(NOW-timedelta(days=days),NOW-timedelta(days=90+days))
               for account,days in (('service-a',7),('service-b',6),('service-c',8))}
        self.reader.read_password=lambda account:facts[account]
        self.run_day(NOW)
        first=next(row for row in self.store.notices() if row['channel']=='teams')
        self.assertEqual({row['account'] for row in json.loads(first['payload_json'])['accounts']},
                         {'service-a','service-c'})
        facts['service-a']=PasswordFacts(NOW+timedelta(days=90),NOW)
        self.run_day(NOW+timedelta(days=1))
        second=[row for row in self.store.notices() if row['channel']=='teams'][-1]
        self.assertEqual({row['account'] for row in json.loads(second['payload_json'])['accounts']},
                         {'service-b','service-c'})
        friday=next(row for row in self.store.notices() if row['channel']=='email' and row['kind']=='password_expired_summary')
        self.assertEqual({row['account'] for row in json.loads(friday['payload_json'])['accounts']},
                         {'service-b','service-c'})
    def test_teams_uses_one_daily_summary_for_all_eligible_accounts(self):
        self.store.sync_accounts(('service-a','service-b'))
        self.reader.password=PasswordFacts(NOW-timedelta(days=7),NOW-timedelta(days=97))
        self.run_day(NOW)
        self.store.plan_notices(now=NOW)
        summaries=[row for row in self.store.notices() if row['channel']=='teams']
        self.assertEqual(len(summaries),1)
        self.assertEqual(summaries[0]['kind'],'password_expired_summary')
        accounts=json.loads(summaries[0]['payload_json'])['accounts']
        self.assertEqual({row['account'] for row in accounts},{'service-a','service-b'})
        self.assertTrue(all(row['expired_days']==7 and row['cycle'] for row in accounts))
        self.assertEqual(sum(row['channel']=='email' for row in self.store.notices()),2)
        self.store.close()
        self.store=DirectoryTasks(self.path)
        self.run_day(NOW)
        self.assertEqual(sum(row['channel']=='teams' for row in self.store.notices()),1)
        self.run_day(NOW+timedelta(days=1))
        self.assertEqual(sum(row['channel']=='teams' for row in self.store.notices()),2)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'directory.db'
        self.store = DirectoryTasks(self.path)
        self.store.sync_accounts(('service-a',))
        self.reader = Reader()

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def run_day(self, now):
        self.store.plan_day(now=now)
        self.store.run_due(self.reader, now=now, limit=20)
        self.store.plan_notices(now=now)

    def test_daily_attempt_and_notice_are_idempotent_across_restart(self):
        self.reader.password=PasswordFacts(NOW-timedelta(days=7),NOW-timedelta(days=97))
        self.run_day(NOW)
        self.store.close()
        self.store = DirectoryTasks(self.path)
        self.run_day(NOW)
        self.assertEqual(len(self.reader.calls), 1)
        self.assertEqual(len(self.store.notices()), 2)
        self.assertEqual(self.store.notices()[0]['channel'], 'teams')

    def test_no_advance_warning_intervals(self):
        for days in (14, 7, 3, 2, 1):
            instant = NOW + timedelta(days=14-days)
            self.run_day(instant)
        self.assertEqual(self.store.notices(),())

    def test_old_email_cycle_does_not_suppress_new_seven_day_policy(self):
        self.reader.password=PasswordFacts(NOW-timedelta(days=7),NOW-timedelta(days=97))
        self.store.plan_day(now=NOW)
        self.store.run_due(self.reader,now=NOW,limit=20)
        cycle=self.store._password('service-a')['cycle']
        with self.store._transaction():
            self.store._connection.execute('INSERT INTO email_cycles VALUES(?)',(cycle,))
        self.store.plan_notices(now=NOW)
        self.store.plan_notices(now=NOW)
        self.assertEqual(sum(row['channel']=='email' for row in self.store.notices()),1)

    def test_expired_notice_starts_at_seven_days_not_fourteen(self):
        self.reader.password=PasswordFacts(NOW,NOW-timedelta(days=90))
        for days in (0,1,5,6):
            self.run_day(NOW+timedelta(days=days))
            self.assertEqual(self.store.notices(),())
        self.run_day(NOW+timedelta(days=7))
        self.assertTrue(self.store.notices())
        self.assertTrue(all(row['days'] is None or row['days']>=7 for row in self.store.notices()))

    def test_expired_teams_daily_email_initial_once_then_friday_summary(self):
        self.reader.password = PasswordFacts(NOW-timedelta(days=7), NOW - timedelta(days=97))
        self.run_day(NOW)  # Thursday 03/12/2026.
        self.run_day(NOW + timedelta(days=1))  # Friday.
        self.run_day(NOW + timedelta(days=2))
        rows = self.store.notices()
        self.assertEqual(sum(row['channel']=='teams' for row in rows), 3)
        self.assertEqual(sum(row['channel']=='email' for row in rows), 2)
        self.assertEqual(self.store.password_view('service-a', now=NOW+timedelta(days=2))['expired_days'], 9)

    def test_password_renewal_ends_expired_cycle(self):
        self.reader.password = PasswordFacts(NOW, NOW - timedelta(days=90))
        self.run_day(NOW)
        count = len(self.store.notices())
        self.reader.password = PasswordFacts(NOW+timedelta(days=90), NOW)
        self.store.request_refresh('refresh-1', ('service-a',), now=NOW)
        self.store.run_due(self.reader, now=NOW, limit=20)
        self.store.plan_notices(now=NOW)
        self.assertEqual(len(self.store.notices()), count)
        self.assertEqual(self.store.password_view('service-a', now=NOW)['status'], 'valid')

    def test_manual_request_replay_does_not_repeat_query_or_notices(self):
        self.reader.password=PasswordFacts(NOW-timedelta(days=7),NOW-timedelta(days=97))
        self.run_day(NOW)
        for _ in range(2):
            self.store.request_refresh('same-request', ('service-a',), now=NOW)
            self.store.run_due(self.reader, now=NOW, limit=20)
        self.assertEqual(len(self.reader.calls), 2)
        self.assertEqual(len(self.store.notices()), 2)

    def test_unavailable_directory_does_not_repeat_daily_attempt_or_use_old_notice(self):
        self.reader.failed = True
        self.run_day(NOW)
        self.run_day(NOW)
        self.assertEqual(len(self.reader.calls), 1)
        self.assertEqual(self.store.password_view('service-a', now=NOW)['status'], 'unavailable')
        self.assertEqual(self.store.notices(), ())

    def test_lockout_65_minutes_then_only_two_extra_checks_five_minutes_apart(self):
        self.store.record_lockout('service-a', 'lock-1', at=NOW, locked=True)
        self.store.run_due(self.reader, now=NOW+timedelta(minutes=64), limit=20)
        self.assertEqual(self.reader.calls, [])
        for minutes in (65, 70, 75, 80):
            self.store.run_due(self.reader, now=NOW+timedelta(minutes=minutes), limit=20)
        self.assertEqual(len(self.reader.calls), 3)
        self.assertTrue(self.store.lockout_view('service-a')['locked'])

    def test_confirmed_unlock_ends_checks_and_newer_lock_invalidates_old_result(self):
        self.store.record_lockout('service-a', 'lock-1', at=NOW, locked=True)
        self.reader.locked = False
        self.store.run_due(self.reader, now=NOW+timedelta(minutes=65), limit=20)
        self.store.run_due(self.reader, now=NOW+timedelta(minutes=70), limit=20)
        self.assertEqual(len(self.reader.calls), 1)
        self.assertFalse(self.store.lockout_view('service-a')['locked'])

    def test_never_expires_and_must_change_have_no_invented_expiry(self):
        self.reader.password = PasswordFacts(None, None, never_expires=True)
        self.run_day(NOW)
        self.assertEqual(self.store.password_view('service-a', now=NOW)['status'], 'never_expires')
        self.assertEqual(self.store.notices(), ())

    def test_disabled_scope_cancels_pending_jobs(self):
        self.store.plan_day(now=NOW)
        self.store.sync_accounts(())
        self.store.run_due(self.reader, now=NOW, limit=20)
        self.assertEqual(self.reader.calls, [])

    def test_missing_old_daily_jobs_are_not_replayed_as_extra_queries_today(self):
        self.store.plan_day(now=NOW-timedelta(days=1))
        self.run_day(NOW)
        self.assertEqual(len(self.reader.calls), 1)

    def test_expiration_later_today_stays_visible_without_notice_or_extra_read(self):
        self.reader.password = PasswordFacts(NOW+timedelta(hours=1), NOW-timedelta(days=90))
        self.run_day(NOW)
        self.assertEqual(self.store.notices(), ())
        self.store.plan_notices(now=NOW+timedelta(hours=1))
        self.assertEqual(len(self.reader.calls), 1)
        self.assertEqual(self.store.notices(),())
        self.assertEqual(self.store.password_view('service-a',now=NOW+timedelta(hours=1))['status'],'expired')

    def test_late_event_cannot_override_newer_directory_observation(self):
        self.store.record_lockout('service-a', 'lock-1', at=NOW, locked=True)
        self.reader.locked = False
        self.store.run_due(self.reader, now=NOW+timedelta(minutes=65))
        self.store.record_lockout('service-a', 'late-lock', at=NOW+timedelta(minutes=30), locked=True)
        self.assertFalse(self.store.lockout_view('service-a')['locked'])

    def test_new_lock_during_query_invalidates_old_result(self):
        self.store.record_lockout('service-a', 'lock-1', at=NOW, locked=True)
        def query(account):
            self.store.record_lockout(account, 'lock-2', at=NOW+timedelta(minutes=66), locked=True)
            return LockoutFacts(False)
        self.reader.read_lockout = query
        self.store.run_due(self.reader, now=NOW+timedelta(minutes=65))
        self.assertTrue(self.store.lockout_view('service-a')['locked'])
        self.assertEqual(self.store.lockout_view('service-a')['revision'], 'lock-2')

    def test_changed_manual_request_identity_is_rejected(self):
        self.store.sync_accounts(('service-a', 'service-b'))
        self.store.request_refresh('request-1', ('service-a',), now=NOW)
        with self.assertRaises(ValueError):
            self.store.request_refresh('request-1', ('service-b',), now=NOW)

    def test_interrupted_daily_attempt_is_not_automatically_repeated(self):
        self.store.plan_day(now=NOW)
        self.store._connection.execute("UPDATE jobs SET status='running',token='synthetic-crash'")
        self.store.close()
        self.store = DirectoryTasks(self.path)
        self.store.recover_interrupted()
        self.run_day(NOW)
        self.assertEqual(len(self.reader.calls), 0)
        self.assertEqual(self.store.password_view('service-a', now=NOW)['status'], 'unavailable')

    def test_event_during_ad_query_is_not_discarded_as_older_than_completion(self):
        self.store.record_lockout('service-a','old-lock',at=NOW,locked=True)
        self.reader.locked=False
        started=NOW+timedelta(minutes=65)
        self.store.run_due(self.reader,now=started,clock=lambda:started+timedelta(seconds=30))
        self.store.record_lockout('service-a','new-during-query',at=started+timedelta(seconds=10),locked=True)
        self.assertTrue(self.store.lockout_view('service-a')['locked'])
