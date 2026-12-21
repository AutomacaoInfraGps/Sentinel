import ast
from copy import deepcopy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from services import operational_replication as shadow, replication_reader as reader
from services import replication_report_storage as storage
from services.replication_report_repository import ReplicationReportError
from services.replication_view import build_replication_view
from services import replication_runtime as runtime
from scripts.replicacao.collect_ad_health import publish
from tests.unit.replication_report_repository_test import sample
from tests.unit import replication_report_storage_test as fixtures
from tests.unit.vpn_manager_only_test import load_function


ROOT = Path(__file__).resolve().parents[2]


class ReplicationReportConsumersTest(unittest.TestCase):
    setUp = fixtures.ReplicationReportStorageTest.setUp
    configure = fixtures.ReplicationReportStorageTest.configure
    initialize = fixtures.ReplicationReportStorageTest.initialize

    def page(self):
        namespace = {'load_data': MagicMock(side_effect=AssertionError('No JSON')),
                     '_load_public_replicacao_json': MagicMock(side_effect=AssertionError('No JSON')),
                     'url_for': lambda name: name,
                     'render_template': lambda name, **values: values}
        load_function('_get_replicacao_total', namespace)
        load_function('_choose_replicacao_data', namespace)
        return load_function('replicacao_ad', namespace)

    def publisher(self):
        def collect(options, directory):
            now = datetime.now(timezone.utc)
            attempt = {'state': 'completed', 'started_at': now.isoformat(), 'finished_at': now.isoformat(),
                       'deadline_at': (now + timedelta(minutes=30)).isoformat()}
            publish(directory / 'report.json', {'version': 1, 'attempt': attempt, 'snapshot': {
                'summary': {'state': 'collected', 'value': sample()['local']}, 'domains': [], 'controllers': [],
                'covered': 0, 'outcome': 'completed', 'finished_at': now.isoformat(), 'stale_after_minutes': 60}})
            return attempt
        namespace = {'collect': MagicMock(side_effect=collect)}
        def run():
            with patch.object(runtime, 'ROOT', self.root), patch.object(runtime, 'allowed_runtime', return_value=True), \
                    patch.object(runtime, 'collect', namespace['collect']), patch.object(runtime, '_write_html'):
                return runtime.run_cycle()
        return run, namespace

    def test_page_uses_primary_choice_and_never_old_reader_or_json(self):
        self.initialize()
        with patch.object(reader, 'project_payload', side_effect=AssertionError('No old reader')):
            result = self.page()()
        self.assertEqual(result['replication'], build_replication_view(sample()['local']))
        payload = sample()
        payload['publica']['controladores'] = 99
        self.repo.save(payload, expected_revision=1)
        self.assertEqual(self.page()()['replication'], build_replication_view(payload['publica']))

    def test_primary_failure_or_partial_flags_return_unavailable_not_empty_success(self):
        for partial in (False, True):
            self.configure()
            if partial:
                self.config.unlink()
            result, status = self.page()()
            self.assertEqual(status, 503)
            self.assertTrue(result['replication']['unavailable'])
            self.assertFalse(self.local.exists())

    def test_actual_publication_reads_revision_before_collection_and_commits_both_sources(self):
        self.initialize()
        route, namespace = self.publisher()
        def collect():
            self.assertEqual(self.db.calls[-1], True)
        original = namespace['collect'].side_effect
        def checked(options, directory):
            collect()
            return original(options, directory)
        namespace['collect'].side_effect = checked
        result = route()
        self.assertEqual(result['state'], 'completed')
        self.assertEqual(self.repo.read().revision, 2)
        self.assertEqual(self.repo.read().payload['publica'], sample()['local'])
        self.assertEqual(result['publication']['backend'], 'postgresql')
        self.assertFalse(self.local.exists())
        self.assertFalse(self.public.exists())

    def test_missing_authority_blocks_collection_and_commit_failure_never_flashes_success(self):
        self.configure()
        route, namespace = self.publisher()
        route()
        namespace['collect'].assert_not_called()
        self.repo.initialize(sample())
        self.db.fail_commit = True
        route, namespace = self.publisher()
        self.assertEqual(route()['state'], 'failed')
        self.assertFalse(self.local.exists())

    def test_actual_web_legacy_publication_keeps_both_json_payloads_without_sql(self):
        route, namespace = self.publisher()
        self.db.calls.clear()
        result = route()
        self.assertEqual(json.loads(self.local.read_text()), sample()['local'])
        self.assertEqual(json.loads(self.public.read_text()), sample()['local'])
        self.assertEqual(self.db.calls, [])
        self.assertEqual(result['publication']['state'], 'completed')

    def test_concurrent_collection_cannot_overwrite_newer_report(self):
        self.initialize()
        route, namespace = self.publisher()
        original = namespace['collect'].side_effect
        def collect(options, directory):
            changed = sample()
            changed['local']['total_servidores'] = 99
            self.repo.save(changed, expected_revision=1)
            return original(options, directory)
        namespace['collect'].side_effect = collect
        result = route()
        self.assertEqual(self.repo.read().payload['local']['total_servidores'], 99)
        self.assertEqual(result['state'], 'failed')

    def test_legacy_api_blocks_powershell_before_starting_when_primary_or_invalid(self):
        self.configure()
        route = load_function('executar_replicacao', {'jsonify': lambda payload: payload, 'url_for': lambda name: name})
        with patch('subprocess.run', side_effect=AssertionError('No PowerShell')), \
                patch.object(runtime, 'request_cycle', return_value={'state': 'queued'}):
            result, status = route()
        self.assertEqual(status, 202)
        self.assertTrue(result['success'])
        run, namespace = self.publisher()
        self.assertEqual(run()['state'], 'failed')
        namespace['collect'].assert_not_called()

    def test_private_details_are_only_attached_to_the_matching_sql_summary(self):
        from services import replication_details
        self.initialize()
        report = {'attempt': {'state': 'completed'}, 'snapshot': {'controllers': [],
                  'summary': {'state': 'collected', 'value': deepcopy(sample()['local'])}}}
        with patch.object(replication_details, 'load_replication_details', return_value=report):
            result = self.page()()
            self.assertTrue(result['replication']['unified'])
        report['snapshot']['summary']['value']['servidores'][0]['nome'] = 'OTHER_PRIVATE'
        with patch.object(replication_details, 'load_replication_details', return_value=report):
            result = self.page()()
            self.assertIsNone(result['replication_details']['snapshot'])
            self.assertNotIn('OTHER_PRIVATE', str(result['replication']))

    def test_collection_failure_does_not_start_file_fallback_when_primary(self):
        self.initialize()
        route = load_function('executar_repadmin', {
            '_run_repadmin_direct': lambda: (None, None)})
        with patch('subprocess.run', side_effect=AssertionError('No PowerShell')), \
                patch.dict('sys.modules', {'config': SimpleNamespace(PROJECT_ROOT=self.root)}):
            result = route()
        self.assertFalse(result['success'])
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_private_report_without_cycle_summary_is_not_attached_to_sql(self):
        from services import replication_details
        self.initialize()
        report = {'attempt': {'state': 'completed'}, 'snapshot': {'controllers': []}}
        with patch.object(replication_details, 'load_replication_details', return_value=report):
            result = self.page()()
        self.assertIsNone(result['replication_details']['snapshot'])
        self.assertEqual(result['replication'], build_replication_view(sample()['local']))

    def test_failed_sql_publication_is_visible_to_status_polling(self):
        self.initialize()
        cycle, namespace = self.publisher()
        collect = namespace['collect'].side_effect
        def fail_after_collection(options, directory):
            attempt = collect(options, directory)
            self.db.fail_commit = True
            return attempt
        namespace['collect'].side_effect = fail_after_collection
        self.assertEqual(cycle()['state'], 'failed')
        with patch.object(runtime, 'ROOT', self.root), patch.object(runtime, '_worker', None):
            status = runtime.collection_status()
        self.assertFalse(status['active'])
        self.assertEqual(status['state'], 'failed')
        self.assertEqual(status['reason'], 'publication_failed')

    def test_missing_sql_authority_is_visible_without_starting_collection(self):
        self.configure()
        cycle, namespace = self.publisher()
        self.assertEqual(cycle()['state'], 'failed')
        namespace['collect'].assert_not_called()
        with patch.object(runtime, 'ROOT', self.root), patch.object(runtime, '_worker', None):
            status = runtime.collection_status()
        self.assertEqual(status['state'], 'failed')
        self.assertEqual(status['reason'], 'publication_failed')
        self.assertFalse(self.local.exists())
        self.assertFalse(self.public.exists())

    def test_primary_public_summary_is_sanitized_and_failure_is_not_zero_counts(self):
        self.initialize()
        route = load_function('api_public_status_replicacao', {'jsonify': lambda payload: payload})
        result = route()
        self.assertEqual(result['controladores'], 2)
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.db.row = None
        result, status = route()
        self.assertEqual(status, 503)
        self.assertIsNone(result['controladores'])
        self.assertIsNone(result['erros'])

    def test_old_shadow_and_reader_refuse_before_json_sql_or_status_publication(self):
        self.configure()
        with patch.object(shadow, 'read_current_snapshot', side_effect=AssertionError('No JSON')), \
                patch.object(shadow, 'connect_collector', side_effect=AssertionError('No SQL')):
            self.assertFalse(shadow.poll_replication_catalog(MagicMock()))
        with patch.object(reader, 'allowed_runtime', return_value=True), \
                patch.object(reader, 'SYNC_CONFIG_PATH', MagicMock()) as config:
            self.assertFalse(reader.enabled())
            with self.assertRaises(reader.ReplicationReadError):
                reader.fetch_snapshot()
            config.read_text.assert_not_called()
        connection = MagicMock()
        with self.assertRaises(shadow.SnapshotError):
            shadow.write_replication_snapshot(connection, MagicMock())
        connection.cursor.assert_not_called()

    def test_unavailable_template_never_displays_zero_health_totals(self):
        from jinja2 import Environment, FileSystemLoader
        environment = Environment(loader=FileSystemLoader(ROOT / 'templates'), autoescape=True)
        source = (ROOT / 'templates/replicacao_simples.html').read_text(encoding='utf-8')
        source = source.replace("{% extends 'base.html' %}", '')
        rendered = environment.from_string(source).render(
            replication={**build_replication_view({}), 'unavailable': True},
            url_for=lambda *args, **kwargs: kwargs.get('filename', '/'), csrf_token=lambda: '',
            get_flashed_messages=lambda **kwargs: [])
        self.assertIn('Nenhuma ausencia de falhas foi confirmada', rendered)
        self.assertNotIn('data-state="ok"', rendered)
        self.assertNotIn('replication/replication.js', rendered)

    def test_existing_mutation_authorization_stays_declared(self):
        text = (ROOT / 'web_config.py').read_text(encoding='utf-8')
        tree = ast.parse(text)
        operators = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                         and any(isinstance(target, ast.Name) and target.id == '_OPERATOR_ONLY_ENDPOINTS'
                                 for target in node.targets))
        for name in ('executar_replicacao', 'executar_replicacao_direto'):
            self.assertIn(name, ast.literal_eval(operators))
            node = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
            self.assertTrue(node.decorator_list)


if __name__ == '__main__':
    unittest.main()
