from dataclasses import dataclass
import time
import unittest

from alertad_v2.capture import SourceUnavailable
from alertad_v2.isolation import IsolatedLog
from alertad_v2.recovery import CoverageGap
from alertad_v2.simulated import SimulatedLog
from tests.test_detection import auth


@dataclass(frozen=True)
class LogFactory:
    mode: str = 'normal'

    def __call__(self):
        if self.mode == 'startup_hang':
            time.sleep(30)
        log = SimulatedLog([auth('a')])
        if self.mode == 'call_hang':
            log.snapshot = lambda: time.sleep(30)
        elif self.mode == 'crash':
            import os
            log.snapshot = lambda: os._exit(19)
        return log


class IsolationTests(unittest.TestCase):
    def test_source_calls_return_validated_pages_without_native_calls_in_parent(self):
        with IsolatedLog(LogFactory(), timeout=2) as port:
            snapshot = port.snapshot()
            page = port.open_range(generation=snapshot.generation, through=snapshot.tail).read_after(
                None, max_events=500, max_bytes=1048576)
            self.assertEqual(len(page.events), 1)
            self.assertEqual(page.events[0].event_key, 'a')
            self.assertEqual(port.health()['status'], 'ready')

    def test_hung_native_call_is_terminated_and_not_reported_as_idle(self):
        with IsolatedLog(LogFactory('call_hang'), timeout=0.7) as port:
            start = time.monotonic()
            with self.assertRaises(SourceUnavailable):
                port.snapshot()
            self.assertLess(time.monotonic() - start, 3)
            self.assertEqual(port.health()['last_error'], 'native_timeout')
            self.assertFalse(port.health()['alive'])

    def test_hung_startup_is_bounded(self):
        with IsolatedLog(LogFactory('startup_hang'), timeout=0.7) as port:
            with self.assertRaises(SourceUnavailable):
                port.snapshot()
            self.assertFalse(port.health()['alive'])

    def test_child_crash_is_reported_without_raw_exception(self):
        with IsolatedLog(LogFactory('crash'), timeout=2) as port:
            with self.assertRaises(SourceUnavailable):
                port.snapshot()
            self.assertEqual(port.health()['last_error'], 'native_process_failed')

    def test_generation_gap_remains_a_gap_across_process_boundary(self):
        with IsolatedLog(LogFactory(), timeout=2) as port:
            port.snapshot()
            with self.assertRaises(CoverageGap) as result:
                port.open_range(generation='wrong-generation', through=None).read_after(None, max_events=1, max_bytes=65536)
            self.assertEqual(result.exception.reason_code, 'generation_changed')
