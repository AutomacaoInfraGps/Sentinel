from datetime import timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from alertad_v2.contracts import Lane
from alertad_v2.detection import EffectStore, EventProcessor
from alertad_v2.journal import SqliteCaptureJournal
from alertad_v2.recovery import RecoveryController, SourceSnapshot, CoverageGap
from alertad_v2.simulated import SimulatedLog
from tests.test_detection import auth
from tests.test_capture_journal import NOW


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'capture.db'
        self.journal = SqliteCaptureJournal(self.path)

    def tearDown(self):
        self.journal.close()
        self.temp.cleanup()

    def test_backlog_does_not_delay_capture_and_alert_for_recent_activity(self):
        log = SimulatedLog([auth('old-' + str(i), -90000) for i in range(20000)])
        controller = RecoveryController(self.journal, log, source_name='local-test', batch_size=100)
        controller.resume()
        log.extend([auth('new-' + str(i)) for i in range(3)])
        result = controller.step()
        self.assertEqual(result['recent'].receipt.inserted, 3)
        self.assertEqual(result['recovery'].receipt.inserted, 100)
        with EffectStore(Path(self.temp.name) / 'effects.db') as effects:
            EventProcessor(self.journal, effects).process_once(now=NOW)
            self.assertEqual([row['kind'] for row in effects.alerts()], ['critical'])
            self.assertEqual(self.journal.pending_counts()[Lane.RECOVERY], 100)
        self.assertFalse(controller.coverage()['source_contiguous'])

    def test_restart_preserves_unread_recent_as_recovery_range(self):
        log = SimulatedLog([auth('a', -30), auth('b', -20)])
        first = RecoveryController(self.journal, log, source_name='test', batch_size=1)
        first.resume()
        log.extend([auth('c', -10), auth('d', -5)])
        first.step()
        self.journal.close()
        self.journal = SqliteCaptureJournal(self.path)
        second = RecoveryController(self.journal, log, source_name='test', batch_size=1)
        second.resume()
        log.extend([auth('e')])
        for _ in range(10):
            second.step()
        self.assertEqual(sum(self.journal.pending_counts().values()), 5)
        self.assertTrue(second.coverage()['source_contiguous'])
        self.assertEqual(len(second.streams(active_only=True)), 1)

    def test_plan_creation_and_checkpoint_seeds_are_atomic(self):
        controller = RecoveryController(self.journal, SimulatedLog([auth('a')]), source_name='test')
        with patch.object(self.journal, '_commit', side_effect=RuntimeError('crash')):
            with self.assertRaises(RuntimeError):
                controller.resume()
        self.assertEqual(controller.streams(), ())
        controller.resume()
        self.assertEqual(len(controller.streams()), 2)

    def test_retention_gap_is_visible_while_recent_capture_continues(self):
        log = SimulatedLog([auth(str(i), -20) for i in range(10)])
        controller = RecoveryController(self.journal, log, source_name='test', batch_size=1)
        controller.resume()
        log.evict_before(8)
        log.extend([auth('recent')])
        result = controller.step()
        self.assertEqual(result['recent'].receipt.inserted, 1)
        self.assertEqual(result['recovery'].status, 'coverage_gap')
        self.assertEqual(controller.coverage()['gaps'], 1)
        self.assertFalse(controller.coverage()['source_contiguous'])

    def test_generation_change_preserves_gap_instead_of_fake_continuity(self):
        log = SimulatedLog([auth('a')])
        first = RecoveryController(self.journal, log, source_name='test')
        first.resume()
        log.reset([auth('b')])
        second = RecoveryController(self.journal, log, source_name='test')
        second.resume()
        for _ in range(3):
            second.step()
        self.assertGreater(second.coverage()['gaps'], 0)
        self.assertFalse(second.coverage()['source_contiguous'])

    def test_failure_in_recent_source_does_not_prevent_bounded_history(self):
        log = SimulatedLog([auth('old', -90000)])
        controller = RecoveryController(self.journal, log, source_name='test')
        controller.resume()
        log.fail_recent = True
        result = controller.step()
        self.assertEqual(result['recent'].status, 'source_unavailable')
        self.assertEqual(result['recovery'].receipt.inserted, 1)

    def test_restart_of_empty_source_does_not_invent_a_gap(self):
        log = SimulatedLog()
        RecoveryController(self.journal, log, source_name='test').resume()
        restarted = RecoveryController(self.journal, log, source_name='test')
        restarted.resume()
        self.assertTrue(restarted.coverage()['source_contiguous'])

    def test_restart_after_recent_gap_recovers_retained_data_before_new_pivot(self):
        log = SimulatedLog([auth(str(i), -10) for i in range(10)])
        first = RecoveryController(self.journal, log, source_name='test', batch_size=1)
        first.resume()
        log.extend([auth(str(i)) for i in range(10, 20)])
        log.evict_before(15)
        self.assertEqual(first.step()['recent'].status, 'coverage_gap')
        # Simulated retained head is represented by the source's new generation;
        # the old generation gap stays documented, independent of the new range.
        log.reset([auth(str(i)) for i in range(15, 20)])
        restarted = RecoveryController(self.journal, log, source_name='test', batch_size=5)
        restarted.resume()
        restarted.step()
        self.assertEqual(sum(self.journal.pending_counts().values()), 5)
        self.assertGreater(restarted.coverage()['gaps'], 0)

    def test_lost_historical_head_recovers_remaining_retained_records_without_erasing_gap(self):
        log = SimulatedLog([auth(str(i), -20) for i in range(10)])
        controller = RecoveryController(self.journal, log, source_name='test', batch_size=1)
        controller.resume()
        log.evict_before(8)
        log.extend([auth('recent')])
        self.assertEqual(controller.step()['recovery'].status, 'coverage_gap')
        for _ in range(8):
            controller.step()
        self.assertEqual(sum(self.journal.pending_counts().values()), 3)
        self.assertEqual(controller.coverage()['gaps'], 1)
        self.assertEqual(controller.coverage()['recovering_ranges'], 0)
        self.assertFalse(controller.coverage()['source_contiguous'])

    def test_lost_recent_cursor_reestablishes_live_capture_and_preserves_gap(self):
        log = SimulatedLog([auth(str(i), -20) for i in range(5)])
        controller = RecoveryController(self.journal, log, source_name='test', batch_size=1)
        controller.resume()
        log.extend(auth(str(i)) for i in range(5, 8))
        log.evict_before(6)
        self.assertEqual(controller.step()['recent'].status, 'coverage_gap')
        controller.step()
        log.extend([auth('fresh-after-gap')])
        self.assertEqual(controller.step()['recent'].receipt.inserted, 1)
        self.assertGreater(controller.coverage()['gaps'], 0)
