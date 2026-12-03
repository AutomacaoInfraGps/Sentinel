import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


PATH = Path(__file__).resolve().parents[2] / 'scripts/diagnose_appgate_selenium.py'
SPEC = importlib.util.spec_from_file_location('appgate_trace', PATH)
TRACE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(TRACE)


class AppGateDiagnosticTest(unittest.TestCase):
    def test_only_whitelisted_aggregate_fields_are_retained(self):
        snapshot = TRACE.sanitize_trace({
            'stage': 'login', 'auth_failure': True, 'password': 'private',
            'events': [{'event': 'login_request', 'endpoint': 'logincheck',
                        'password_matches': True, 'postData': 'private', 'cookies': 'private'},
                       {'event': 'login_response', 'http_status': 200, 'return_code': -1,
                        'responseText': 'private'}],
        })
        self.assertNotIn('private', str(snapshot))
        self.assertEqual(snapshot['events'][1]['return_code'], -1)
        self.assertTrue(snapshot['events'][0]['password_matches'])

    def test_unknown_strings_and_untrusted_types_are_dropped(self):
        result = TRACE.sanitize_trace({'stage': 'private', 'events': [
            {'event': 'private'}, {'event': 'login_response', 'endpoint': 'private',
                                 'http_status': 'private', 'return_code': True,
                                 'auth_failure': 'private'}, None,
        ]})
        self.assertEqual(result['stage'], 'unknown')
        self.assertEqual(result['events'], [{'event': 'login_response'}])

    def test_trace_observes_xhr_without_changing_request_body(self):
        self.assertIn('originalSend.call(this, body)', TRACE.INSTALL_TRACE)
        self.assertIn("addEventListener('loadend'", TRACE.INSTALL_TRACE)
        self.assertNotIn('document.cookie', TRACE.INSTALL_TRACE)
        self.assertNotIn('getAllResponseHeaders', TRACE.INSTALL_TRACE)

    def test_failed_capture_collects_before_quit_and_redacts_exception(self):
        from selenium import webdriver
        driver = Mock()
        driver.capabilities = {'browserVersion': '158.0.0.0'}
        order = []
        driver.execute_script.return_value = {
            'stage': 'login', 'auth_failure': True,
            'events': [{'event': 'login_response', 'http_status': 200, 'return_code': -1}],
        }
        driver.execute_script.side_effect = lambda *args: (
            order.append('collect') or driver.execute_script.return_value)
        driver.quit.side_effect = lambda: order.append('quit')
        fake = SimpleNamespace(PUBLIC_BASE=Path('unused'),
                               _appgate_submit_login=Mock(return_value=True),
                               _appgate_dashboard_ready=Mock(return_value=False))
        def capture():
            active = webdriver.Edge()
            try:
                fake._appgate_submit_login(active, 'user-test', 'private-password')
                fake._appgate_dashboard_ready(active)
                raise RuntimeError('private-password')
            finally:
                active.quit()
        fake.gerar_print_appgate = capture
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(TRACE, 'ROOT', Path(directory)), \
                patch.object(sys, 'argv', ['diagnostic']), \
                patch.object(sys, 'path', sys.path.copy()), \
                patch.dict(sys.modules, {'gps_print': fake}), \
                patch.object(webdriver, 'Edge', Mock(return_value=driver)), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(TRACE.main(), 1)
            files = list((Path(directory) / 'logs').glob('appgate-selenium-*.json'))
            self.assertEqual(len(files), 1)
            report = json.loads(files[0].read_text(encoding='utf-8'))
            self.assertEqual(report['exception_type'], 'RuntimeError')
            self.assertEqual(report['snapshots'][0]['events'][0]['return_code'], -1)
            self.assertNotIn('private-password', output.getvalue())
            self.assertNotIn('private-password', files[0].read_text())
        self.assertEqual(order[-2:], ['collect', 'quit'])

    def test_manual_mode_never_calls_automatic_submit_and_records_mismatch(self):
        from selenium import webdriver
        driver = Mock()
        driver.capabilities = {'browserVersion': '158.0.0.0'}
        driver.execute_script.return_value = {
            'stage': 'dashboard', 'events': [
                {'event': 'login_request', 'user_matches': True, 'password_matches': False},
            ],
        }
        original_submit = Mock()
        fake = SimpleNamespace(PUBLIC_BASE=Path('unused'),
                               _appgate_submit_login=original_submit,
                               _appgate_dashboard_ready=Mock(return_value=True))
        def capture():
            active = webdriver.Edge()
            try:
                self.assertTrue(fake._appgate_submit_login(active, 'test-user', 'private-password'))
            finally:
                active.quit()
        fake.gerar_print_appgate = capture
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(TRACE, 'ROOT', Path(directory)), \
                patch.object(sys, 'argv', ['diagnostic', '--manual-login']), \
                patch.object(sys, 'path', sys.path.copy()), \
                patch.dict(sys.modules, {'gps_print': fake}), \
                patch.object(webdriver, 'Edge', Mock(return_value=driver)), \
                patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(TRACE.main(), 0)
            report = json.loads(next((Path(directory) / 'logs').glob('*.json')).read_text())
            self.assertEqual(report['input_mode'], 'manual')
            self.assertFalse(report['snapshots'][0]['events'][0]['password_matches'])
        original_submit.assert_not_called()
        driver.execute_cdp_cmd.assert_not_called()
        driver.find_element.assert_not_called()


if __name__ == '__main__':
    unittest.main()
