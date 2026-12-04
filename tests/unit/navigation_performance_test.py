import ast
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from flask import Flask
import services
from services.request_timing import configure_request_timing, notification_timing


ROOT = Path(__file__).resolve().parents[2]


def load_functions(names, namespace):
    tree = ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8-sig'))
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    for node in nodes:
        node.decorator_list = []
    exec(compile(ast.Module(body=nodes, type_ignores=[]), 'web_config.py', 'exec'), namespace)
    return namespace


class NotificationNavigationPerformanceTest(unittest.TestCase):
    def test_76_servers_reload_catalog_once_without_changing_projection(self):
        servers = [{'id': str(i), 'ip': f'10.0.0.{i}', 'regional': f'REG_{i % 31}',
                    'status': 'offline', 'ultima_verificacao': '2026-12-04T11:00:00+00:00'}
                   for i in range(1, 77)]
        catalog = {}
        for server in servers:
            canonical = dict(server, status='online', ultima_verificacao='2026-12-04T11:01:00+00:00')
            catalog.setdefault(server['regional'], {'servidores': []})['servidores'].append(canonical)
        manager = SimpleNamespace(recarregar_regionais=Mock(return_value={'regionais': catalog}))
        projection = Mock(side_effect=lambda item, **kwargs: dict(item))
        namespace = load_functions(
            {'_reconcile_notification_servers', '_operational_record_is_newer', '_parse_operational_datetime'},
            {'gerenciador_regionais': manager, 'datetime': datetime, 'timezone': timezone},
        )
        with patch.object(services, 'server_connectivity', SimpleNamespace(project=projection), create=True):
            result = namespace['_reconcile_notification_servers'](servers)
        manager.recarregar_regionais.assert_called_once_with()
        self.assertEqual(len(result), 76)
        self.assertTrue(all(item['status'] == 'online' for item in result))
        self.assertTrue(all(item['status'] == 'offline' for item in servers))
        self.assertEqual(projection.call_count, 76)
        self.assertEqual(projection.call_args_list[0].kwargs, {'regional': 'REG_1'})

    def test_empty_notifications_do_not_reload_catalog(self):
        manager = SimpleNamespace(recarregar_regionais=Mock())
        namespace = load_functions({'_reconcile_notification_servers'}, {'gerenciador_regionais': manager})
        with patch.object(services, 'server_connectivity', SimpleNamespace(), create=True):
            self.assertEqual(namespace['_reconcile_notification_servers']([]), [])
        manager.recarregar_regionais.assert_not_called()

    def test_cache_metadata_does_not_prepare_map_but_default_map_behavior_is_unchanged(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'map.json'
            path.write_text(json.dumps({'cache_atualizado_em': datetime.now().isoformat(),
                                        'regionais': []}), encoding='utf-8')
            links, servers = Mock(), Mock()
            namespace = load_functions({'_mapa_carregar_cache'}, {
                '_MAPA_CACHE_FILE': path, 'json': json, 'datetime': datetime,
                '_mapa_sincronizar_links_payload': links,
                '_mapa_sincronizar_servidores_payload': servers,
                'current_app': SimpleNamespace(logger=Mock()),
            })
            payload, age = namespace['_mapa_carregar_cache'](sincronizar=False)
            self.assertEqual(payload['regionais'], [])
            self.assertIsInstance(age, float)
            links.assert_not_called()
            servers.assert_not_called()
            namespace['_mapa_carregar_cache']()
            links.assert_called_once()
            servers.assert_called_once()


class RequestTimingTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        configure_request_timing(self.app)

        @self.app.get('/page/<user>')
        def page(user):
            with notification_timing():
                pass
            return 'ok'

    def test_timings_are_separate_and_contain_no_url_or_query(self):
        with patch('services.request_timing.monotonic', side_effect=[0, .1, .3, 1.2]):
            with self.assertLogs(self.app.logger, level='WARNING') as logs:
                response = self.app.test_client().get('/page/private-user?password=private-value')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['Server-Timing'], 'app;dur=1200.0, notifications;dur=200.0')
        self.assertIn('endpoint=page', logs.output[0])
        self.assertNotIn('private-user', str(logs.output))
        self.assertNotIn('private-value', str(logs.output))

    def test_fast_response_does_not_emit_slow_log(self):
        with patch.object(self.app.logger, 'warning') as warning:
            response = self.app.test_client().get('/page/test')
        self.assertIn('Server-Timing', response.headers)
        warning.assert_not_called()

    def test_no_request_context_is_safe(self):
        with notification_timing():
            pass


if __name__ == '__main__':
    unittest.main()
