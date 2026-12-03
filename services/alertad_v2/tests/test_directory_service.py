from datetime import timedelta
import json
from pathlib import Path
import tempfile
import threading
import unittest

from alertad_v2.directory_service import DirectoryService
from alertad_v2.directory_tasks import DirectoryTasks, PasswordFacts, LockoutFacts
from alertad_v2.detection import EffectStore
from alertad_v2.journal import SqliteCaptureJournal
from alertad_v2.recovery import RecoveryController
from alertad_v2.runtime import Runtime
from alertad_v2.simulated import SimulatedLog
from tests.test_capture_journal import NOW
from tests.test_detection import auth


class FakeReader:
    def __init__(self):
        self.entered, self.release = threading.Event(), threading.Event()
        self.block = False
        self.failed = False

    def read_password(self, account):
        self.entered.set()
        if self.block:
            self.release.wait(5)
        if self.failed:
            raise RuntimeError('private diagnostic')
        return PasswordFacts(NOW+timedelta(days=14), NOW-timedelta(days=76))

    def read_lockout(self, account):
        return LockoutFacts(False)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.effects = EffectStore(self.root/'effects.db')
        self.reader = FakeReader()
        self.service = DirectoryService(self.root, ('service-a',), reader=self.reader, clock=lambda: NOW, poll_seconds=0.02)

    def tearDown(self):
        self.reader.release.set()
        self.service.stop(timeout=2)
        self.effects.close()
        self.temp.cleanup()

    def test_waiting_for_ad_does_not_block_capture_or_security_effects(self):
        self.reader.block = True
        self.service.start()
        self.assertTrue(self.reader.entered.wait(2))
        with SqliteCaptureJournal(self.root/'capture.db') as journal:
            source = SimulatedLog()
            runtime = Runtime(RecoveryController(journal, source, source_name='test'), self.effects,
                              self.root/'health.json', free_bytes=lambda: 1024**3)
            runtime.start(now=NOW)
            source.extend(auth(i) for i in range(3))
            runtime.step(now=NOW)
            self.assertEqual(len(self.effects.alerts()), 1)
            self.assertFalse(self.reader.release.is_set())
        self.reader.release.set()
        self.assertTrue(self.service.stop(timeout=2))

    def test_daily_attempt_survives_service_restart_without_new_query(self):
        self.service.start()
        self.assertTrue(self.reader.entered.wait(2))
        self.assertTrue(self.service.stop(timeout=2))
        reader = FakeReader()
        second = DirectoryService(self.root, ('service-a',), reader=reader, clock=lambda: NOW, poll_seconds=0.02)
        second.start()
        self.assertTrue(second.ready.wait(2))
        second.stop(timeout=2)
        self.assertFalse(reader.entered.is_set())

    def test_unexpected_reader_failure_is_visible_and_sanitized(self):
        self.reader.failed = True
        self.service.start()
        self.assertTrue(self.reader.entered.wait(2))
        self.assertTrue(self.service.stop(timeout=2))
        health = json.loads((self.root/'directory-health.json').read_text())
        self.assertEqual(health['status'], 'failed')
        self.assertNotIn('private diagnostic', str(health))

    def test_observed_lock_state_is_bridged_idempotently_without_modifying_effects(self):
        self.effects._connection.execute("INSERT INTO accounts(account_id,name,locked,lock_at,lock_key) VALUES(?,?,?,?,?)",
            ('service-a','synthetic',1,(NOW-timedelta(minutes=70)).isoformat(timespec='microseconds'),'lock-1'))
        self.service.start()
        self.assertTrue(self.service.ready.wait(2))
        self.reader.entered.wait(2)
        self.assertTrue(self.service.stop(timeout=2))
        with DirectoryTasks(self.root/'directory.db') as store:
            state = store.lockout_view('service-a')
            self.assertIsNotNone(state)
            self.assertFalse(state['locked'])
        self.assertTrue(self.effects.account('service-a')['locked'])

    def test_second_service_cannot_overwrite_the_owners_health(self):
        self.reader.block = True
        self.service.start()
        self.assertTrue(self.reader.entered.wait(2))
        before = (self.root/'directory-health.json').read_bytes()
        second = DirectoryService(self.root, ('service-a',), reader=FakeReader(), clock=lambda: NOW)
        second.start()
        self.assertTrue(second.ready.wait(2))
        self.assertTrue(second.stop(timeout=2))
        self.assertEqual(second.health()['status'], 'failed')
        self.assertEqual((self.root/'directory-health.json').read_bytes(), before)
