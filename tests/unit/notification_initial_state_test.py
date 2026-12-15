import ast
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from flask import Flask, render_template
from services.request_timing import notification_timing


ROOT = Path(__file__).resolve().parents[2]


class NotificationInitialStateTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__, template_folder=str(ROOT / 'templates'))
        self.payload = {
            'success': True, 'notifications': [{
                'id': 'alert', 'title': 'Conhecido', 'message': '<script>alert(1)</script>',
                'regional': 'REG_TEST', 'severity': 'critical', 'read': False,
                'url': '/regionais', 'icon': 'bi-bell',
            }], 'unread_count': 1, 'snapshot_fresh': True, 'refreshing': False,
        }
        self.builder = Mock(return_value=self.payload)
        self.user = SimpleNamespace(is_authenticated=True)
        namespace = {'current_user': self.user, '_notification_payload': self.builder,
                     'notification_timing': notification_timing,
                     'current_app': SimpleNamespace(logger=Mock())}
        tree = ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8-sig'))
        node = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == 'inject_initial_notifications')
        node.decorator_list = []
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'web_config.py', 'exec'), namespace)
        self.processor = namespace['inject_initial_notifications']
        self.app.context_processor(self.processor)
        for endpoint in ('api_notifications', 'api_notifications_seen', 'api_notifications_clear'):
            self.app.add_url_rule('/' + endpoint, endpoint=endpoint, view_func=lambda: '')

    def test_navigation_never_builds_notifications_or_queries_user_state(self):
        with self.app.test_request_context('/'):
            html = render_template('components/notification_bell.html')
        self.builder.assert_not_called()
        self.assertIn('Carregando alertas...', html)
        self.assertIn('id="notificationInitialState">null</script>', html)
        self.assertIn('id="notificationEmpty" hidden', html)
        self.assertIn('data-list-url="/api_notifications"', html)

    def test_template_still_safely_supports_explicit_initial_payload(self):
        with self.app.test_request_context('/'):
            html = render_template('components/notification_bell.html',
                                   initial_notifications=lambda: self.payload)
        self.builder.assert_not_called()
        self.assertIn('<strong>Conhecido</strong>', html)
        self.assertIn('id="notificationCount">1</span>', html)
        self.assertIn('1 alerta ativo', html)
        self.assertNotIn('Carregando alertas...', html)
        self.assertNotIn('<script>alert(1)</script>', html)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', html)
        encoded = html.split('id="notificationInitialState">', 1)[1].split('</script>', 1)[0]
        self.assertEqual(json.loads(encoded), self.payload)

    def test_anonymous_does_not_load_notifications(self):
        self.user.is_authenticated = False
        self.assertIsNone(self.processor()['initial_notifications']())
        self.builder.assert_not_called()

    def test_failure_does_not_break_page_and_preserves_api_fallback(self):
        self.builder.side_effect = OSError('unavailable')
        with self.app.test_request_context('/'):
            html = render_template('components/notification_bell.html')
        self.assertIn('id="notificationInitialState">null</script>', html)
        self.assertIn('Carregando alertas...', html)

    def test_empty_snapshot_is_rendered_without_loading_state(self):
        self.payload.update(notifications=[], unread_count=0)
        with self.app.test_request_context('/'):
            html = render_template('components/notification_bell.html',
                                   initial_notifications=lambda: self.payload)
        self.assertIn('0 alertas ativos', html)
        self.assertIn('id="notificationEmpty">', html)
        self.assertNotIn('Carregando alertas...', html)

    def test_script_does_not_wait_for_external_libraries(self):
        base = (ROOT / 'templates/base.html').read_text(encoding='utf-8')
        self.assertEqual(base.count("filename='notifications/notifications.js'"), 1)
        self.assertLess(base.index("filename='notifications/notifications.js'"),
                        base.index('<script src="https://cdn.jsdelivr.net'))

    def test_stale_empty_snapshot_does_not_claim_everything_is_fine(self):
        self.payload.update(notifications=[], unread_count=0, snapshot_fresh=False)
        with self.app.test_request_context('/'):
            html = render_template('components/notification_bell.html',
                                   initial_notifications=lambda: self.payload)
        self.assertIn('Dados operacionais desatualizados', html)
        self.assertNotIn('Tudo tranquilo por aqui', html)


if __name__ == '__main__':
    unittest.main()
