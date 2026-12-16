import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from alertad_v2.detection import EffectStore
from alertad_v2.journal import SqliteCaptureJournal
from alertad_v2.recovery import RecoveryController
from alertad_v2.runtime import Runtime, read_health, load_scope
from alertad_v2.simulated import SimulatedLog
from tests.test_capture_journal import NOW
from tests.test_detection import auth


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.journal = SqliteCaptureJournal(self.root / 'capture.db')
        self.effects = EffectStore(self.root / 'effects.db')
        self.source = SimulatedLog([auth('old', -90000)])
        self.controller = RecoveryController(self.journal, self.source, source_name='test')
        self.runtime = Runtime(self.controller, self.effects, self.root / 'health.json',
                               free_bytes=lambda: 1024 ** 3)

    def tearDown(self):
        self.effects.close()
        self.journal.close()
        self.temp.cleanup()

    def test_finite_round_records_health_and_processes_recent_without_external_messages(self):
        self.runtime.start(now=NOW)
        self.source.extend([auth(i) for i in range(3)])
        health = self.runtime.step(now=NOW)
        self.assertEqual(health['status'], 'recovering')
        self.assertEqual(len(self.effects.alerts()), 1)
        self.assertEqual(health['external_messages'], 0)
        self.assertFalse(read_health(self.root / 'health.json', now=NOW)['stale'])

    def test_busy_effect_store_does_not_ack_or_stop_capture(self):
        self.runtime.start(now=NOW)
        self.source.extend([auth(i) for i in range(3)])
        error = sqlite3.OperationalError('synthetic')
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        with patch.object(self.effects, 'apply', side_effect=error):
            health = self.runtime.step(now=NOW)
        self.assertEqual(health['status'], 'database_busy')
        self.assertEqual(self.journal.pending_counts()['recent'], 3)
        self.runtime.step(now=NOW)
        self.assertEqual(len(self.effects.alerts()), 1)

    def test_low_disk_does_not_read_or_advance_source(self):
        self.runtime.start(now=NOW)
        self.source.extend([auth('new')])
        self.runtime.free_bytes = lambda: 100
        with patch.object(self.controller, 'step', wraps=self.controller.step) as step:
            health = self.runtime.step(now=NOW)
        self.assertEqual(health['status'], 'storage_pressure')
        self.assertEqual(step.call_count, 0)
        self.assertEqual(sum(self.journal.pending_counts().values()), 0)

    def test_stale_health_can_be_detected_without_opening_databases(self):
        from datetime import timedelta
        self.runtime.start(now=NOW)
        health = read_health(self.root / 'health.json', now=NOW + timedelta(minutes=2))
        self.assertTrue(health['stale'])
        self.assertEqual(health['status'], 'heartbeat_expired')

    def test_non_busy_database_error_is_visible_and_reraised(self):
        self.runtime.start(now=NOW)
        self.source.extend([auth(1)])
        with patch.object(self.effects, 'apply', side_effect=sqlite3.OperationalError('private diagnostic')):
            with self.assertRaises(sqlite3.OperationalError):
                self.runtime.step(now=NOW)
        raw = (self.root / 'health.json').read_text()
        self.assertNotIn('private diagnostic', raw)
        self.assertEqual(json.loads(raw)['status'], 'fatal')

    def test_scope_loader_is_bounded_and_uses_only_enabled_accounts(self):
        scope = self.root / 'scope.json'
        scope.write_text(json.dumps({'assinatura': 'AlertAD-Autenticacoes', 'dominioDns': 'example.test',
            'contas': [{'SID': 'S-1-5-21-1-2-3-10', 'SamAccountName': 'service-a', 'Enabled': True},
                       {'SID': 'S-1-5-21-1-2-3-11', 'SamAccountName': 'disabled', 'Enabled': False}]}))
        value = load_scope(scope)
        self.assertEqual(len(value.accounts), 1)
        self.assertEqual(value.accounts['S-1-5-21-1-2-3-10'], 'service-a')

    def test_queue_pressure_drains_without_new_capture(self):
        from alertad_v2.contracts import CaptureBatch, Cursor, Lane
        self.runtime.start(now=NOW)
        self.journal.append(CaptureBatch('test-feed', Lane.RECENT, None, Cursor('1', 'test', 1), (auth('one'),)))
        self.runtime.max_pending = 1000
        with patch.object(self.controller, 'step') as capture:
            health = self.runtime.step(now=NOW)
        self.assertEqual(capture.call_count, 0)
        self.assertEqual(health['status'], 'queue_pressure')
        self.assertEqual(sum(self.journal.pending_counts().values()), 0)

    def test_windows_reader_sharing_race_does_not_lose_health_update(self):
        import os
        from alertad_v2.runtime import write_health
        original = os.replace
        attempts = []
        def replace(source, target):
            attempts.append(1)
            if len(attempts) == 1:
                raise PermissionError('synthetic reader open')
            return original(source, target)
        with patch('alertad_v2.runtime.os.replace', side_effect=replace):
            write_health(self.root/'health.json', {'status':'synthetic'})
        self.assertEqual(json.loads((self.root/'health.json').read_text())['status'], 'synthetic')
        self.assertEqual(len(list(self.root.glob('*.tmp'))), 0)

    def test_per_lane_metrics_and_failures_remain_visible_at_shutdown(self):
        self.runtime.start(now=NOW)
        self.source.fail_recent = True
        self.runtime.step(now=NOW)
        self.source.fail_recent = False
        self.source.extend([auth('new')])
        self.runtime.step(now=NOW)
        health = self.runtime.stop(now=NOW)
        self.assertEqual(health['lane_captured_entries'], {'recent': 1, 'recovery': 1})
        self.assertEqual(health['source_failure_steps']['recent'], 1)
        self.assertEqual(health['latest_seen_occurrence_utc']['recent'], NOW.isoformat(timespec='microseconds'))

    def test_round_processes_recent_and_history_without_unbounded_drain(self):
        self.runtime.start(now=NOW)
        self.source.extend([auth(i) for i in range(3)])
        with patch('alertad_v2.runtime.time.monotonic', return_value=0.0):
            self.runtime.step(now=NOW)
        self.assertEqual(sum(self.journal.pending_counts().values()), 0)
        self.assertEqual(self.runtime.processed, 4)

    def test_processing_budget_does_not_allow_more_than_one_slow_batch(self):
        ticks = [0.0]
        def process(**kwargs):
            ticks[0] += 0.2
            return 500
        self.runtime.start(now=NOW)
        with patch.object(self.runtime.processor, 'process_once', side_effect=process) as worker, \
                patch('alertad_v2.runtime.time.monotonic', side_effect=lambda: ticks[0]):
            self.runtime.step(now=NOW)
        self.assertEqual(worker.call_count, 1)

    def test_processing_batch_limit_stops_a_fast_consumer_without_draining_forever(self):
        self.runtime.start(now=NOW)
        with patch.object(self.runtime.processor, 'process_once', return_value=500) as worker, \
                patch('alertad_v2.runtime.time.monotonic', return_value=0.0):
            self.runtime.step(now=NOW)
        self.assertEqual(worker.call_count, 4)

    def test_finished_retained_recovery_is_distinct_from_gap_free_history(self):
        self.runtime.start(now=NOW)
        self.source.evict_before(1)
        self.source.extend([auth('fresh')])
        for _ in range(4):
            health = self.runtime.step(now=NOW)
        self.assertEqual(health['coverage']['recovering_ranges'], 0)
        self.assertEqual(health['coverage']['gaps'], 1)
        self.assertEqual(health['status'], 'capturing_with_gaps')
