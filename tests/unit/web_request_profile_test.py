from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from flask import Flask, g
from services import web_request_profile as profile
from services.request_timing import configure_request_timing


class RequestProfileTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'profile.json'
        self.env = patch.dict('os.environ', COMPUTERNAME='RIGEL', SENTINEL_RUNTIME_MODE='production')
        self.env.start()
        self.addCleanup(self.env.stop)
        self.config = patch.object(profile, 'CONFIG_PATH', self.path)
        self.config.start()
        self.addCleanup(self.config.stop)
        profile._counts.clear()
        self.app = Flask(__name__)
        self.app.testing = True
        configure_request_timing(self.app)
        @self.app.route('/login', methods=['GET', 'POST'])
        def login():
            # Values must never become profile output.
            secret = 'PRIVATE_PASSWORD'
            return 'ok'
        @self.app.route('/notifications', endpoint='api_notifications')
        def notifications():
            return 'ok'
        @self.app.route('/regions', endpoint='listar_regionais')
        def regions():
            return 'ok'
        @self.app.route('/other')
        def other():
            return 'ok'
        @self.app.route('/failure', endpoint='failure')
        def failure():
            raise RuntimeError('PRIVATE_FAILURE')

    def enable(self, minutes=10):
        self.path.write_text(json.dumps({'enabled': True,
            'expires_at': (datetime.now(timezone.utc)+timedelta(minutes=minutes)).isoformat()}))

    def test_default_does_not_start_profiler_or_change_response(self):
        with patch.object(profile.cProfile, 'Profile') as create:
            self.assertEqual(self.app.test_client().get('/notifications').data, b'ok')
        create.assert_not_called()

    def test_profiles_real_request_only_twice_and_does_not_log_secrets_or_path(self):
        self.enable()
        with patch.object(self.app.logger, 'warning') as log:
            for _ in range(3):
                self.assertEqual(self.app.test_client().post('/login', data={'password':'PRIVATE_POST'}).status_code, 200)
        samples = [call for call in log.call_args_list if call.args[0] == '[request-profile] %s']
        self.assertEqual(len(samples), 2)
        text = samples[0].args[1]
        result = json.loads(text)
        self.assertEqual(result['endpoint'], 'login')
        self.assertTrue(result['funcoes'])
        self.assertGreaterEqual(result['cpu_thread_ms'], 0)
        self.assertNotIn('PRIVATE', text)
        self.assertNotIn(str(Path(__file__).parent), text)
        self.assertIsNone(sys.getprofile())

    def test_expired_too_long_or_invalid_flags_do_not_profile(self):
        for minutes in [-1, 20]:
            self.enable(minutes)
            with patch.object(profile.cProfile, 'Profile') as create:
                self.app.test_client().get('/notifications')
                create.assert_not_called()
        for content in ['[]', '{', 'null', '{"enabled":true,"expires_at":null}']:
            self.path.write_text(content)
            with patch.object(profile.cProfile, 'Profile') as create:
                self.app.test_client().get('/notifications')
                create.assert_not_called()

    def test_wrong_runtime_unselected_endpoint_and_login_get_not_profiled(self):
        self.enable()
        with patch.object(profile.cProfile, 'Profile') as create:
            self.app.test_client().get('/other')
            self.app.test_client().get('/login')
            with patch.dict('os.environ', COMPUTERNAME='OTHER'):
                self.app.test_client().get('/notifications')
            with patch.dict('os.environ', SENTINEL_RUNTIME_MODE='hml'):
                self.app.test_client().get('/notifications')
            create.assert_not_called()

    def test_failure_stops_profile_and_preserves_exception(self):
        self.enable()
        self.app.view_functions['api_notifications'] = self.app.view_functions['failure']
        with self.assertRaisesRegex(RuntimeError, 'PRIVATE_FAILURE'):
            self.app.test_client().get('/notifications')
        self.assertIsNone(sys.getprofile())

    def test_teardown_without_response_disables_profiler(self):
        profiler = Mock()
        with self.app.test_request_context('/notifications'):
            profile._profiler_lock.acquire()
            g.web_request_profile = (profiler, 'api_notifications', 0, 0)
            profile.abandon()
            profile.abandon()
        profiler.disable.assert_called_once()

    def test_existing_external_profiler_preserved(self):
        self.enable()
        with patch.object(profile.sys, 'getprofile', return_value=object()), patch.object(profile.cProfile, 'Profile') as create:
            self.app.test_client().get('/notifications')
        create.assert_not_called()

    def test_diagnostic_failure_does_not_break_page(self):
        self.enable()
        with patch.object(profile.cProfile, 'Profile', side_effect=RuntimeError('profiling unavailable')):
            self.assertEqual(self.app.test_client().get('/notifications').data, b'ok')

    def test_concurrent_request_is_not_blocked_or_profiled_twice(self):
        from concurrent.futures import ThreadPoolExecutor
        import threading
        self.enable()
        barrier = threading.Barrier(2)
        def view():
            barrier.wait(timeout=5)
            return 'ok'
        self.app.view_functions['api_notifications'] = view
        def run():
            response = self.app.test_client().get('/notifications')
            return response.status_code, sys.getprofile()
        with patch.object(self.app.logger, 'warning') as log, ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: run(), range(2)))
        self.assertEqual(results, [(200, None), (200, None)])
        self.assertEqual(sum(call.args[0] == '[request-profile] %s' for call in log.call_args_list), 1)
        self.assertFalse(profile._profiler_lock.locked())


if __name__ == '__main__':
    unittest.main()
