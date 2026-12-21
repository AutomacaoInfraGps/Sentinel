import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from services.access_review_v1.activity import CollectionActivity
from services.access_review_v1.runner import _drain_details


class CollectionActivityTest(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.events = []
        self.monitor = CollectionActivity(lambda *event: self.events.append(event), clock=lambda: self.now)

    def test_wait_notices_are_throttled_and_do_not_claim_deadlock(self):
        self.now = 59
        self.monitor.tick()
        self.assertFalse(self.events)
        self.now = 60
        self.monitor.tick()
        self.monitor.tick()
        self.assertEqual(len(self.events), 1)
        self.assertIn('COLLECTOR_PROCESS_RUNNING', self.events[0][1])
        self.now = 180
        self.monitor.tick()
        self.assertEqual(self.events[-1][0], 'warning')
        self.assertIn('COLLECTOR_WAITING', self.events[-1][1])
        self.assertIn('não confirma travamento', self.events[-1][1])

    def test_real_milestone_resumes_and_resets_silence_without_resetting_total(self):
        self.now = 180
        self.monitor.tick()
        self.now = 190
        self.monitor.observe('AD_LOCAL_SERVER', 'Servidor 3/42', 'running')
        self.assertIn('COLLECTOR_ACTIVITY_RESUMED', self.events[-1][1])
        self.now = 250
        self.monitor.tick()
        self.assertIn('Servidor 3/42', self.events[-1][1])
        self.assertIn('Tempo total: 250s', self.events[-1][1])
        self.assertIn('há 60s', self.events[-1][1])
        self.assertEqual(self.events[-1][0], 'running')

    def test_structured_events_reach_front_and_technical_log_without_raw_exception(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'events.jsonl'
            payload = dict(code='AD_LOCAL_SERVER', stage='RAW_SECRET', target='SRV01\nnext',
                           status='warning', current=3, total=42, error_type='PermissionError',
                           exception='PASSWORD=SECRET')
            path.write_text(json.dumps(payload) + '\n', encoding='utf-8')
            with self.assertLogs('services.access_review_v1', level='INFO') as logs:
                _drain_details(path, 0, lambda *event: self.events.append(event), 'windows', activity=self.monitor)
            text = self.events[0][2]
            self.assertIn('[AD_LOCAL_SERVER]', text)
            self.assertIn('(3/42)', text)
            self.assertIn('ACCESS_DENIED', text)
            self.assertNotIn('\n', text)
            self.assertNotIn('SECRET', text + str(logs.output))
            self.assertIn('code=AD_LOCAL_SERVER', str(logs.output))

    def test_unknown_event_code_does_not_reach_front(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'events.jsonl'
            path.write_text(json.dumps(dict(code='SECRET', stage='SECRET', status='running')) + '\n')
            _drain_details(path, 0, lambda *event: self.events.append(event), 'windows')
            self.assertFalse(self.events)

    def test_capture_counts_advance_bar_and_leave_room_for_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'events.jsonl'
            path.write_text(''.join(json.dumps(dict(code='AD_CAPTURE_PROGRESS', status='completed', current=n, total=4))+'\n' for n in (1,2,4)))
            values = []
            _drain_details(path, 0, lambda *event: None, 'windows', progress=values.append)
            self.assertEqual([v['percent'] for v in values], [32,47,76])
            self.assertEqual(values[-1]['current'], 4)
            self.assertTrue(all(v['percent'] < 100 for v in values))

    def test_capture_inner_failure_has_specific_front_code_and_sanitized_native_log(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'events.jsonl'
            payload = dict(code='AD_CAPTURE', status='warning', target='controle-2',
                           error_type='MethodInvocationException', inner_type='PathTooLongException',
                           operation='SAVE_PNG', error_code='CAPTURE_PATH_TOO_LONG', path_length=267,
                           hresult=-2147024690, script_line=12, exception='SECRET_NEVER_DISPLAY')
            path.write_text(json.dumps(payload)+'\n')
            with self.assertLogs('services.access_review_v1.runner', level='WARNING') as logs:
                _drain_details(path, 0, lambda *event: self.events.append(event), 'windows')
            self.assertIn('CAPTURE_PATH_TOO_LONG', self.events[0][2])
            self.assertIn('SAVE_PNG', str(logs.output))
            self.assertIn('267', str(logs.output))
            self.assertIn('PathTooLongException', str(logs.output))
            self.assertNotIn('SECRET_NEVER_DISPLAY', str(logs.output)+str(self.events))

    def test_drain_does_not_republish_previous_events(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'events.jsonl'
            path.write_text(json.dumps(dict(code='AD_DOMAIN', status='completed')) + '\n')
            offset = _drain_details(path, 0, lambda *event: self.events.append(event), 'windows')
            _drain_details(path, offset, lambda *event: self.events.append(event), 'windows')
            self.assertEqual(len(self.events), 1)

    def test_event_being_written_is_read_on_next_poll(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'events.jsonl'
            payload = json.dumps(dict(code='AD_DOMAIN', status='running'))
            path.write_text(payload[:15])
            offset = _drain_details(path, 0, lambda *event: self.events.append(event), 'windows')
            self.assertEqual(offset, 0)
            self.assertFalse(self.events)
            with path.open('a') as stream:
                stream.write(payload[15:] + '\n')
            _drain_details(path, offset, lambda *event: self.events.append(event), 'windows')
            self.assertEqual(len(self.events), 1)

    def test_startup_database_failure_is_logged_before_reservation_consumption(self):
        from services.access_review_v1 import run_automate
        execution = '550e8400-e29b-41d4-a716-446655440002'
        error = sqlite3.OperationalError('SECRET')
        error.sqlite_errorname = 'SQLITE_READONLY'
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(run_automate, 'DATA_ROOT', Path(directory)), \
                 patch.object(run_automate, 'execute', side_effect=error), \
                 patch('sys.argv', ['run_automate', '--execution-id', execution]), \
                 patch('builtins.print') as output:
                self.assertEqual(run_automate.main(), 1)
            text = (Path(directory) / 'runtime' / f'automate-{execution}.log').read_text(encoding='utf-8')
            self.assertIn('AUTOMATE_EXECUTOR_STARTING', text)
            self.assertIn('DATABASE_READONLY', text)
            self.assertNotIn('SECRET', text)
            self.assertNotIn('SECRET', str(output.call_args))

    def test_atomic_event_keeps_executor_claim_and_existing_progress(self):
        from services.access_review_v1.persistence import JobStore, public_job
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory))
            job = dict(id='synthetic', created_at=1, status='running', percent=45,
                       meta={'_automate': {'state': 'executing'}, 'events': []})
            store.save(job)
            for _ in range(2):
                store.append_event('synthetic', 'queue', 'running', '[AUTOMATE_EXECUTING] Executor iniciado.')
            stored = store.get('synthetic')
            self.assertEqual(stored['percent'], 45)
            self.assertEqual(stored['meta']['_automate']['state'], 'executing')
            self.assertEqual(stored['meta']['event_count'], 2)
            self.assertEqual(len(public_job(stored)['meta']['events']), 2)

    def test_heartbeat_does_not_report_alive_after_process_exit(self):
        from unittest.mock import Mock
        from services.access_review_v1.runner import _wait_with_progress
        process, heartbeat = Mock(), Mock()
        process.poll.return_value = 0
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(_wait_with_progress(process, 10, Path(directory)/'none', None, heartbeat=heartbeat), 0)
        heartbeat.assert_not_called()


if __name__ == '__main__':
    unittest.main()
