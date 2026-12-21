import ast
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from flask import Flask, g, has_request_context, request
import services
from services import server_connectivity
from services.request_timing import configure_request_timing, notification_timing, timed_stage


ROOT = Path(__file__).resolve().parents[2]


def load_functions(names, namespace):
    tree = ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8-sig'))
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    for node in nodes:
        node.decorator_list = []
    exec(compile(ast.Module(body=nodes, type_ignores=[]), 'web_config.py', 'exec'), namespace)
    return namespace


class NotificationNavigationPerformanceTest(unittest.TestCase):
    def setUp(self):
        isolate = patch('services.regional_structure_storage.enabled', return_value=False)
        isolate.start()
        self.addCleanup(isolate.stop)

    def test_map_catalog_loop_reloads_once_and_projects_same_servers_and_links(self):
        catalog = {f'REG_{i}': {'servidores': [{'id': str(i)}], 'links': [{'nome': 'WAN'}]}
                   for i in range(51)}
        manager = SimpleNamespace(recarregar_regionais=Mock(return_value={'regionais': catalog}))
        tree = ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8-sig'))
        node = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == '_montar_dados_mapa_monitoramento')
        node.decorator_list = []
        # Isola o primeiro lote, sem executar as demais fontes do mapa.
        loop_index = next(i for i, item in enumerate(node.body) if isinstance(item, ast.For))
        node.body = node.body[:loop_index + 1] + [ast.Return(value=ast.Name(id='regionais', ctx=ast.Load()))]
        ast.fix_missing_locations(node)
        namespace = {
            'gerenciador_regionais': manager, '_MAPA_DEVICE_GROUPS': (),
            '_display_regional_catalog': lambda: manager.recarregar_regionais()['regionais'],
            '_mapa_criar_regional': lambda code, info: {'servidores': []},
            '_mapa_servidor_tempo_real': lambda item, code: dict(item),
            '_mapa_links_regionais': lambda info: info['links'],
        }
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'web_config.py', 'exec'), namespace)
        result = namespace['_montar_dados_mapa_monitoramento']()
        self.assertEqual(result, catalog)
        manager.recarregar_regionais.assert_called_once_with()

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
            {'gerenciador_regionais': manager, 'datetime': datetime, 'timezone': timezone,
             '_display_regional_catalog': lambda: manager.recarregar_regionais()['regionais']},
        )
        with patch.object(server_connectivity, 'project', projection):
            result = namespace['_reconcile_notification_servers'](servers)
        manager.recarregar_regionais.assert_called_once_with()
        self.assertEqual(len(result), 76)
        self.assertTrue(all(item['status'] == 'online' for item in result))
        self.assertTrue(all(item['status'] == 'offline' for item in servers))
        self.assertEqual(projection.call_count, 76)
        self.assertEqual(projection.call_args_list[0].kwargs, {'regional': 'REG_1', 'audit_surface': 'notificacoes'})

    def test_empty_notifications_do_not_reload_catalog(self):
        manager = SimpleNamespace(recarregar_regionais=Mock())
        namespace = load_functions({'_reconcile_notification_servers'}, {'gerenciador_regionais': manager})
        with patch.object(services, 'server_connectivity', SimpleNamespace(), create=True):
            self.assertEqual(namespace['_reconcile_notification_servers']([]), [])
        manager.recarregar_regionais.assert_not_called()

    def test_catalog_reuse_is_request_local_and_write_requests_always_reload(self):
        manager = SimpleNamespace(recarregar_regionais=Mock(return_value={'regionais': {'REG_A': {}}}))
        namespace = load_functions({'_display_regional_catalog', '_available_regional_codes'}, {
            'gerenciador_regionais': manager, 'has_request_context': has_request_context,
            'request': request, 'g': g,
        })
        app = Flask(__name__)
        with app.test_request_context('/'):
            self.assertEqual(namespace['_available_regional_codes'](), ['REG_A'])
            self.assertEqual(namespace['_display_regional_catalog'](), {'REG_A': {}})
            manager.recarregar_regionais.assert_called_once_with()
        manager.recarregar_regionais.return_value = {'regionais': {'REG_B': {}}}
        with app.test_request_context('/'):
            self.assertEqual(namespace['_available_regional_codes'](), ['REG_B'])
        self.assertEqual(manager.recarregar_regionais.call_count, 2)
        with app.test_request_context('/', method='POST'):
            namespace['_display_regional_catalog']()
            namespace['_display_regional_catalog']()
        self.assertEqual(manager.recarregar_regionais.call_count, 4)
        namespace['_display_regional_catalog']()
        namespace['_display_regional_catalog']()
        self.assertEqual(manager.recarregar_regionais.call_count, 6)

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

    def test_named_stages_accumulate_without_leaking_between_requests(self):
        @timed_stage('service_auth')
        def authenticate():
            return 'authorized'

        @self.app.get('/stages')
        def stages():
            self.assertEqual(authenticate(), 'authorized')
            authenticate()
            return 'ok'

        with patch('services.request_timing.monotonic', side_effect=[0, .1, .3, .4, .7, 1.2]):
            with self.assertLogs(self.app.logger, level='WARNING') as logs:
                response = self.app.test_client().get('/stages')
        self.assertIn('service_auth;dur=500.0', response.headers['Server-Timing'])
        self.assertIn('service_auth_ms=500.0', logs.output[0])
        response = self.app.test_client().get('/page/test')
        self.assertNotIn('service_auth', response.headers['Server-Timing'])

    def test_stage_preserves_return_value_and_exceptions_without_context(self):
        @timed_stage('test')
        def identity(value):
            if value is None:
                raise ValueError('expected')
            return value
        self.assertEqual(identity('ok'), 'ok')
        with self.assertRaises(ValueError):
            identity(None)


if __name__ == '__main__':
    unittest.main()
