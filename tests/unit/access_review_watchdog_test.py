"""Supervisor: prazos, corridas com PAD e término confirmado, sem AD ou processos reais de terceiros."""
import os
import json
from pathlib import Path
import tempfile
import time
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
import psutil

from services.access_review_v1.persistence import JobStore
from services.access_review_v1.run_automate import execute
from services.access_review_v1.watchdog import Watchdog, request_stop, stop_result, terminate_executor, start_watchdog
from services.access_review_v1.outcomes import exit_code


class WatchdogTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = JobStore(self.root)
        self.identifier = str(uuid4())
        self.now = [time.time()]
        self.job = {'id':self.identifier, 'kind':'revisao_acessos', 'status':'running', 'created_at':self.now[0],
                    'meta':{'attribution':{'trigger':'manual','requester':'pessoa'},
                            'mode':'completa', 'audits':['windows'], 'windows_output':'ambos',
                            '_automate':{'state':'executing','at':self.now[0],
                                         'process':{'pid':os.getpid(),'created':psutil.Process().create_time()}}}}
        self.store.claim(self.job)
        self.terminate = Mock()
        self.guard = Watchdog(self.root, self.identifier, now=lambda:self.now[0], terminate=self.terminate)

    def test_deadline_requests_stop_waits_grace_and_only_releases_after_death(self):
        self.now[0] += 3600
        self.assertTrue(self.guard.tick())
        self.assertEqual(stop_result(self.root, self.identifier)['code'], 'REVIEW_TIMEOUT')
        self.terminate.assert_not_called()
        self.now[0] += 59
        self.guard.tick()
        self.terminate.assert_not_called()
        self.now[0] += 1
        self.guard.tick()
        self.terminate.assert_called_once_with(self.job['meta']['_automate']['process'], self.identifier)
        self.assertEqual(self.store.get(self.identifier)['status'], 'running')
        with patch('psutil.Process', side_effect=psutil.NoSuchProcess(123)):
            self.assertFalse(self.guard.tick())
        result = self.store.get(self.identifier)['result']
        self.assertEqual(result['outcome'], 'interrupted')
        self.assertEqual(result['code'], 'REVIEW_TIMEOUT')

    def test_access_denied_keeps_reservation_and_explains_intervention(self):
        request_stop(self.root, self.identifier, 'REVIEW_CANCELLED')
        self.guard.tick()
        self.now[0] += 60
        self.terminate.side_effect = psutil.AccessDenied()
        self.guard.tick()
        self.assertEqual(self.store.active()['id'], self.identifier)
        self.assertIn('WATCHDOG_INTERVENTION_REQUIRED', self.store.get(self.identifier)['message'])

    def test_native_executor_exit_is_detected_without_a_front_page(self):
        with patch('psutil.Process', side_effect=psutil.NoSuchProcess(123)):
            current = self.store.refresh(self.identifier)
        self.assertEqual(current['result']['code'], 'AUTOMATE_EXECUTOR_STOPPED')
        self.assertEqual(current['meta']['outcome'], 'interrupted')
        self.terminate.assert_not_called()

    def test_unconfirmed_cloud_cancellation_does_not_release_a_live_executor(self):
        self.assertTrue(self.guard.tick())
        self.assertEqual(self.store.get(self.identifier)['status'], 'running')
        self.terminate.assert_not_called()

    def test_pending_timeout_closes_reservation_and_blocks_late_pad(self):
        self.job['meta']['_automate'] = {'state':'dispatched','at':self.now[0]-601}
        self.store.save(self.job)
        self.assertFalse(self.guard.tick())
        self.assertEqual(self.store.get(self.identifier)['result']['code'], 'AUTOMATE_TIMEOUT')
        with patch('services.access_review_v1.run_automate.run_access_review') as collect:
            with self.assertRaises(ValueError):
                execute(self.identifier, self.root)
            collect.assert_not_called()

    def test_pending_operator_cancel_has_distinct_result(self):
        self.job['meta']['_automate'] = {'state':'dispatched','at':self.now[0]}
        self.store.save(self.job)
        request_stop(self.root, self.identifier, 'REVIEW_CANCELLED')
        self.assertTrue(self.store.cancel_pending_automate(self.identifier))
        result = self.store.get(self.identifier)['result']
        self.assertEqual(result['outcome'], 'cancelled')
        self.assertFalse(result['success'])
        self.assertEqual(exit_code(result), 0)

    def test_first_stop_reason_and_grace_survive_supervisor_restart(self):
        request_stop(self.root, self.identifier, 'REVIEW_CANCELLED')
        self.guard.tick()
        request_stop(self.root, self.identifier, 'REVIEW_TIMEOUT')
        self.assertEqual(stop_result(self.root, self.identifier)['code'], 'REVIEW_CANCELLED')
        self.now[0] += 61
        restarted = Watchdog(self.root, self.identifier, now=lambda:self.now[0], terminate=self.terminate)
        restarted.tick()
        self.terminate.assert_called_once()

    def test_kill_never_targets_reused_pid_or_wrong_command(self):
        process = Mock()
        process.create_time.return_value = 2
        terminate_executor({'pid':4,'created':1}, self.identifier, process_factory=lambda pid:process)
        process.kill.assert_not_called()
        process.create_time.return_value = 1
        process.cmdline.return_value = ['python.exe','web_config.py']
        with self.assertRaises(ValueError):
            terminate_executor({'pid':4,'created':1}, self.identifier, process_factory=lambda pid:process)
        process.kill.assert_not_called()

    def test_kill_only_identified_executor_and_its_revalidated_children(self):
        process, child, reused = Mock(), Mock(), Mock()
        process.create_time.return_value = 1
        process.cmdline.return_value = ['python.exe','-m','services.access_review_v1.run_automate','--execution-id',self.identifier]
        child.create_time.return_value = 10
        reused.create_time.side_effect = [20,21]
        process.children.return_value = [child,reused]
        terminate_executor({'pid':4,'created':1}, self.identifier, process_factory=lambda pid:process)
        child.kill.assert_called_once()
        reused.kill.assert_not_called()
        process.kill.assert_called_once()

    def test_completed_execution_is_not_touched(self):
        self.job['status'] = 'completed'
        self.store.save(self.job)
        self.now[0] += 4000
        self.assertFalse(self.guard.tick())
        self.terminate.assert_not_called()

    def test_native_watchdog_stops_only_its_owned_sleep_process(self):
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)',
            'services.access_review_v1.run_automate', '--execution-id', self.identifier],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            self.job['meta']['_automate']['process'] = {'pid':child.pid, 'created':psutil.Process(child.pid).create_time()}
            self.store.save(self.job)
            native = Watchdog(self.root, self.identifier, now=lambda:self.now[0])
            self.now[0] += 3600
            native.tick()
            self.now[0] += 60
            native.tick()
            child.wait(timeout=5)
            self.assertFalse(native.tick())
            self.assertEqual(self.store.get(self.identifier)['result']['code'], 'REVIEW_TIMEOUT')
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)

    def test_existing_supervisor_can_be_confirmed_without_cross_account_pid_access(self):
        from filelock import FileLock
        ready = self.root / 'runtime' / ('watchdog-'+self.identifier+'.ready.json')
        ready.parent.mkdir(exist_ok=True)
        ready.write_text(json.dumps({'pid':123,'created':1,'at':time.time()}), encoding='utf-8')
        with FileLock(str(ready.parent / ('watchdog-'+self.identifier+'.lock'))), \
             patch('services.access_review_v1.watchdog.DATA_ROOT', self.root), \
             patch('services.access_review_v1.watchdog.psutil.Process', side_effect=psutil.AccessDenied()), \
             patch('services.access_review_v1.watchdog.subprocess.Popen') as spawn:
            start_watchdog(self.identifier, self.root)
            spawn.assert_not_called()


if __name__ == '__main__':
    unittest.main()
