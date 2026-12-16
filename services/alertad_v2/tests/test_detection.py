from datetime import timedelta
import itertools
import json
import random
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from alertad_v2.contracts import Envelope, PendingEvent, Lane
from alertad_v2.detection import EffectStore, EventProcessor
from alertad_v2.journal import SqliteCaptureJournal
from tests.test_capture_journal import NOW, batch


def auth(key, seconds=0, event_id=4771, account='service-a', outcome='failure'):
    return Envelope(str(key), NOW + timedelta(seconds=seconds), json.dumps({
        'kind': 'authentication', 'account_id': account, 'account_name': account,
        'event_id': event_id, 'outcome': outcome}))


def pending(*events):
    return tuple(PendingEvent(event, Lane.RECENT, NOW) for event in events)


class DetectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = EffectStore(Path(self.temp.name) / 'effects.db')

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_out_of_order_threshold_is_critical_and_replay_is_idempotent(self):
        rows = pending(auth(1), auth(2, -30), auth(3, -10))
        self.store.apply(rows, now=NOW)
        self.store.apply(rows, now=NOW)
        self.assertEqual(self.store.account('service-a')['failures_hour'], 3)
        self.assertEqual([row['kind'] for row in self.store.alerts()], ['critical'])
        self.assertEqual(len(self.store.outbox()), 1)

    def test_every_arrival_order_has_same_exact_counts(self):
        for index, order in enumerate(itertools.permutations((0, -10, -20))):
            account = 'permutation-' + str(index)
            self.store.apply(pending(*(auth(str(index) + '-' + str(i), second, account=account)
                                       for i, second in enumerate(order))), now=NOW)
            self.assertEqual(self.store.account(account)['failures_hour'], 3)

    def test_protocols_are_not_summed_as_unique_logins(self):
        self.store.apply(pending(*(auth(i, event_id=code) for i, code in enumerate((4625, 4771, 4776)))), now=NOW)
        self.assertEqual(self.store.account('service-a')['failures_hour'], 1)
        self.assertEqual(self.store.alerts(), ())

    def test_exact_window_left_exclusive_right_inclusive_and_tick_expires(self):
        self.store.apply(pending(auth(1, -3600), auth(2, -3599), auth(3)), now=NOW)
        self.assertEqual(self.store.account('service-a')['failures_hour'], 2)
        self.store.tick(now=NOW + timedelta(seconds=1))
        self.assertEqual(self.store.account('service-a')['failures_hour'], 1)

    def test_late_history_does_not_replace_current_lock_state_or_send_messages(self):
        def lock(key, seconds, code):
            return Envelope(key, NOW + timedelta(seconds=seconds), json.dumps({
                'kind': 'lockout', 'account_id': 'service-a', 'account_name': 'service-a', 'event_id': code}))
        self.store.apply(pending(lock('unlock', 0, 4767)), now=NOW)
        self.store.apply(pending(lock('old-lock', -90000, 4740)), now=NOW)
        self.assertFalse(self.store.account('service-a')['locked'])
        self.assertEqual(len(self.store.outbox()), 1)

    def test_access_exception_keeps_counts_and_lockout_alerts(self):
        self.store.set_access_exceptions(['fortinet'])
        rows = [auth(i, account='Fortinet') for i in range(3)]
        rows.append(Envelope('lock', NOW, json.dumps({'kind': 'lockout', 'account_id': 'Fortinet',
            'account_name': 'Fortinet', 'event_id': 4740})))
        self.store.apply(pending(*rows), now=NOW)
        self.assertEqual(self.store.account('Fortinet')['failures_hour'], 3)
        self.assertEqual([row['kind'] for row in self.store.alerts()], ['locked'])

    def test_malformed_event_is_quarantined_without_stopping_other_accounts(self):
        self.store.apply(pending(Envelope('bad', NOW, '{"kind":"authentication"}'), auth('good')), now=NOW)
        self.assertEqual(self.store.quarantine_count(), 1)
        self.assertEqual(self.store.account('service-a')['failures_hour'], 1)

    def test_failed_commit_does_not_publish_effects(self):
        with patch.object(self.store, '_commit', side_effect=RuntimeError('synthetic failure')):
            with self.assertRaises(RuntimeError):
                self.store.apply(pending(auth(1), auth(2), auth(3)), now=NOW)
        self.assertEqual(self.store.alerts(), ())
        self.assertIsNone(self.store.account('service-a'))

    def test_effect_commit_before_queue_ack_survives_restart_without_duplicate(self):
        with SqliteCaptureJournal(Path(self.temp.name) / 'capture.db') as journal:
            from alertad_v2.contracts import CaptureBatch
            original = batch([0, 1, 2])
            journal.append(CaptureBatch(original.source, original.lane, None, original.next_cursor,
                                       tuple(auth(i) for i in range(3))))
            processor = EventProcessor(journal, self.store)
            with patch.object(journal, 'acknowledge_processed', side_effect=RuntimeError('crash boundary')):
                with self.assertRaises(RuntimeError):
                    processor.process_once(now=NOW)
            self.store.close()
            self.store = EffectStore(Path(self.temp.name) / 'effects.db')
            EventProcessor(journal, self.store).process_once(now=NOW)
            self.assertEqual(sum(journal.pending_counts().values()), 0)
            self.assertEqual(len(self.store.alerts()), 1)
            self.assertEqual(self.store.account('service-a')['failures_hour'], 3)

    def test_clock_cannot_go_backwards(self):
        self.store.apply(pending(auth(1)), now=NOW)
        with self.assertRaises(ValueError):
            self.store.tick(now=NOW - timedelta(seconds=1))

    def test_incremental_counts_match_exact_reference_across_late_batches_and_expiry(self):
        rng = random.Random(47)
        accepted = []
        for batch_number in range(12):
            instant = NOW + timedelta(seconds=batch_number * 400)
            rows = tuple(auth(str(batch_number) + '-' + str(i),
                              seconds=batch_number * 400 - rng.randrange(7200),
                              event_id=rng.choice((4625, 4771, 4776)), account='a' + str(i % 3)) for i in range(50))
            self.store.apply(pending(*rows), now=instant)
            accepted.extend(rows)
            for account in ('a0', 'a1', 'a2'):
                counts = {code: sum(json.loads(row.payload_json)['account_id'] == account
                                   and json.loads(row.payload_json)['event_id'] == code
                                   and instant - timedelta(hours=1) < row.occurred_at <= instant
                                   for row in accepted) for code in (4625, 4771, 4776)}
                self.assertEqual(self.store.account(account)['failures_hour'], max(counts.values()))
            before = len(self.store.alerts())
            self.store.apply(pending(*rows), now=instant)
            self.assertEqual(len(self.store.alerts()), before)

    def test_windows_scope_filter_is_separate_from_immutable_capture_evidence(self):
        from alertad_v2.windows_source import Scope, parse_xml
        from tests.test_windows_source import XML
        scope = Scope({'S-1-5-21-1-2-3-10': 'service-a'}, domains=('example.test',))
        self.store.scope = scope
        self.store.apply(pending(parse_xml(XML)), now=NOW + timedelta(seconds=1))
        self.assertEqual(self.store.account('S-1-5-21-1-2-3-10')['failures_hour'], 1)
        other = parse_xml(XML.replace('S-1-5-21-1-2-3-10', 'S-1-5-21-9-9-9-99').replace('<EventRecordID>100</EventRecordID>', '<EventRecordID>101</EventRecordID>'))
        self.store.apply(pending(other), now=NOW + timedelta(seconds=1))
        self.assertIsNone(self.store.account('S-1-5-21-9-9-9-99'))
        self.assertEqual(self.store.quarantine_count(), 0)
