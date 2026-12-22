import ast
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from services import replication_runtime as runtime
from services import replication_details
from tests.unit.vpn_manager_only_test import load_function


ROOT = Path(__file__).resolve().parents[2]


class ReplicationIntegrationTest(unittest.TestCase):
    def test_background_keeps_the_existing_five_minute_wait_after_each_cycle(self):
        class EndLoop(BaseException):
            pass
        tree = ast.parse((ROOT / 'gerenciador_atualizacoes.py').read_text(encoding='utf-8'))
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'check_replication')
        sleep, update = MagicMock(side_effect=EndLoop), MagicMock()
        namespace = {'log_message': MagicMock(), 'update_status': update, 'time': SimpleNamespace(sleep=sleep)}
        exec(compile(ast.Module(body=[function], type_ignores=[]), '<manager>', 'exec'), namespace)
        with patch.object(runtime, 'run_cycle', return_value={'state': 'partial'}) as run:
            with self.assertRaises(EndLoop):
                namespace['check_replication']()
        self.assertEqual(runtime.INTERVAL_SECONDS, 300)
        run.assert_called_once_with()
        update.assert_called_once_with('replicacao_ad', 300)
        sleep.assert_called_once_with(300)

    def test_unified_page_does_not_load_an_unrelated_legacy_or_sql_source(self):
        report = {'attempt': {'state': 'completed'}, 'snapshot': {'summary': {'state': 'collected', 'value':
                  {'timestamp': '2026-12-15T19:00:00+00:00', 'servidores': [], 'erros_operacionais': []}},
                  'controllers': []}}
        namespace = {'load_data': MagicMock(side_effect=AssertionError('legacy read')),
                     '_load_public_replicacao_json': MagicMock(side_effect=AssertionError('public read')),
                     'url_for': lambda name: '/api/replicacao/coleta',
                     'render_template': lambda name, **kwargs: kwargs}
        page = load_function('replicacao_ad', namespace)
        with patch.object(replication_details, 'load_replication_details', return_value=report):
            result = page()
        self.assertTrue(result['replication']['unified'])
        self.assertEqual(result['replication']['timestamp'], '2026-12-15T19:00:00+00:00')

    def test_manual_route_only_queues_and_status_route_only_reads(self):
        namespace = {'flash': MagicMock(), 'redirect': lambda value: value,
                     'url_for': lambda name, **kwargs: (name, kwargs), 'jsonify': lambda value: value}
        route = load_function('executar_replicacao_direto', namespace)
        with patch.object(runtime, 'request_cycle', return_value={'state': 'queued'}) as request:
            self.assertEqual(route(), ('replicacao_ad', {'coleta': 1}))
            request.assert_called_once_with()
        api = load_function('executar_replicacao', namespace)
        with patch.object(runtime, 'request_cycle', return_value={'state': 'busy'}) as request:
            payload, status_code = api()
            self.assertEqual(status_code, 202)
            self.assertEqual(payload['state'], 'busy')
            self.assertFalse(payload['json_gerado'])
            request.assert_called_once_with()
        status = load_function('api_replication_collection_status', namespace)
        with patch.object(runtime, 'collection_status', return_value={'active': True}) as read:
            self.assertEqual(status(), {'active': True})
            read.assert_called_once_with()

    def test_dashboard_no_longer_launches_an_independent_repadmin(self):
        text = (ROOT / 'executar_tudo.py').read_text(encoding='utf-8')
        block = text.split('# === 3. CONSOME A COLETA UNIFICADA')[1].split('# === 4.')[0]
        self.assertIn('publish_last_summary()', block)
        self.assertNotIn('subprocess.run', block)
        tree = ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8'))
        route = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                     and node.name == 'api_replication_collection_status')
        self.assertIn('login_required', [node.id for node in route.decorator_list if isinstance(node, ast.Name)])

    def test_public_summary_prefers_the_configured_file_published_by_the_cycle(self):
        from services import replication_reader
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / 'replicacao.json'
            target.write_text(json.dumps({'timestamp': '2026-12-15T16:00:00', 'total_servidores': 3,
                'servidores_saudaveis': 3, 'servidores_problemas': 0, 'erros_operacionais': []}), encoding='utf-8')
            namespace = {'jsonify': lambda payload: payload, 'REPLICACAO_JSON': target}
            route = load_function('api_public_status_replicacao', namespace)
            with patch.dict('os.environ', {'USERPROFILE': str(root)}), \
                    patch.object(replication_reader, 'project_payload', side_effect=lambda value, **kwargs: value):
                result = route()
            self.assertEqual(result['controladores'], 3)
            self.assertEqual(result['ultima_verificacao'], '16:00')


if __name__ == '__main__':
    unittest.main()
