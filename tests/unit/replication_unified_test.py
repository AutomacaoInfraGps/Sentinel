from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from core.secret_store import _InterprocessFileLock
from scripts.replicacao import collect_ad_health as collector
from services import replication_runtime as runtime
from services.replication_details import read_report
from services.replication_summary import parse_summary, summary_observation
from services.replication_view import build_replication_view
from tests.unit.replication_details_test import DOMAIN, HOST, collected, worker_result


SAMPLE = '''Source DSA          largest delta    fails/total %% error
DC01                05m:11s          1 / 20    5 (1722) RPC unavailable
Destination DSA     largest delta    fails/total %% error
DC01                >60 days        0 / 5     0
 58 - dc02.example.test
'''


class ReplicationUnifiedTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        context = patch.object(runtime, 'begin_publication', return_value=SimpleNamespace(primary=False))
        context.start()
        self.addCleanup(context.stop)

    def report(self):
        directory = self.root / 'instance/replication-ad'
        options = collector.parse_args(['--domain', DOMAIN, '--include-diagnostics'])
        with patch.object(collector, 'invoke_worker', side_effect=worker_result):
            collector.collect(options, directory)
        return read_report(directory / 'report.json')

    def test_summary_preserves_counts_percentage_error_and_long_delta(self):
        result = parse_summary(SAMPLE)
        self.assertEqual(result['servidores'][0]['falhas'], 1)
        self.assertEqual(result['servidores'][0]['parceiros'], 20)
        self.assertEqual(result['servidores'][0]['erros'], 1)
        self.assertIn('1722', result['servidores'][0]['detalhes'])
        self.assertEqual(result['servidores'][1]['delta'], '>60 days')
        self.assertEqual(result['total_servidores'], 2)
        self.assertEqual(result['servidores_problemas'], 2)

    def test_summary_parses_portuguese_and_missing_data_does_not_become_success(self):
        result = parse_summary('DSA de origem delta falhas/total\nDC01 00:01:00 0 / 0 0\n'
                               'DSA Destino delta falhas/total\nDC02 02m:00s 0 / 8 0\n')
        self.assertEqual([row['tipo'] for row in result['servidores']], ['Origem', 'Destino'])
        self.assertEqual(result['servidores'][0]['status'], 'Unknown')
        self.assertEqual(result['servidores_saudaveis'], 1)
        self.assertEqual(summary_observation(collected({'exit_code': 0, 'output': 'not a summary'}))['reason'],
                         'summary_unrecognized')
        self.assertEqual(summary_observation(collector.inconclusive('timeout'))['reason'], 'timeout')
        partial = summary_observation(collected({'exit_code': 58, 'output': SAMPLE}))
        self.assertEqual(partial['state'], 'inconclusive')
        self.assertEqual(len(partial['value']['servidores']), 2)

    def test_short_names_are_joined_only_when_inventory_identity_is_unique(self):
        report = self.report()
        data = report['snapshot']['summary']['value']
        view = build_replication_view({}, report)
        self.assertTrue(view['unified'])
        self.assertEqual(view['controllers'], 1)
        self.assertEqual(view['rows'][0]['name'], HOST)
        other = {**report['snapshot']['controllers'][0], 'host': 'dc01.other.test'}
        report['snapshot']['controllers'].append(other)
        view = build_replication_view({}, report)
        self.assertEqual(view['rows'][0]['name'], 'DC01')
        self.assertEqual(data['servidores'][0]['nome'], 'DC01')

    def test_missing_summary_does_not_import_old_metrics_into_new_cycle(self):
        report = self.report()
        report['snapshot']['summary'] = collector.inconclusive('timeout')
        old = parse_summary(SAMPLE)
        result = build_replication_view(old, report)
        self.assertEqual(result['controllers'], 1)
        self.assertEqual(result['rows'][0]['state'], 'unknown')
        self.assertIsNone(result['rows'][0]['total'])
        self.assertEqual(result['timestamp'], '')
        self.assertEqual(build_replication_view(old), build_replication_view(old, None))

    def test_compatibility_exports_are_atomic_escaped_and_keep_local_timestamps(self):
        report = self.report()
        report['snapshot']['summary']['value']['timestamp'] = '2026-12-15T19:00:00+00:00'
        report['snapshot']['summary']['value']['servidores'][0]['nome'] = '<script>bad</script>'
        original = deepcopy(report)
        targets = [self.root / 'data/replicacao.json', self.root / 'public/replicacao.json']
        html = self.root / 'public/replsummary.html'
        result = runtime.publish_compatibility(report, targets, [html])
        self.assertEqual(result['state'], 'completed')
        self.assertEqual(targets[0].read_bytes(), targets[1].read_bytes())
        payload = json.loads(targets[0].read_text(encoding='utf-8'))
        self.assertEqual(payload['timestamp'], '2026-12-15T16:00:00')
        self.assertNotIn('<script>', html.read_text(encoding='utf-8'))
        self.assertIn('&lt;script&gt;', html.read_text(encoding='utf-8'))
        self.assertEqual(report, original)
        report['snapshot']['summary'] = collector.inconclusive('timeout')
        before = targets[0].read_bytes()
        self.assertEqual(runtime.publish_compatibility(report, targets, [html])['state'], 'skipped')
        self.assertEqual(targets[0].read_bytes(), before)

    def test_runtime_runs_one_cycle_and_publishes_existing_consumers(self):
        real_publish = runtime.publish_compatibility
        with patch.object(runtime, 'ROOT', self.root), patch.object(runtime, 'allowed_runtime', return_value=True), \
                patch.object(collector, 'invoke_worker', side_effect=worker_result), \
                patch.object(runtime, 'publish_compatibility', side_effect=lambda report, **kwargs: real_publish(report,
                    [self.root / 'data/replicacao.json'], [self.root / 'output/replsummary.html'])) as publish:
            result = runtime.run_cycle()
        self.assertEqual(result['state'], 'partial')
        self.assertEqual(result['publication']['state'], 'completed')
        publish.assert_called_once()
        report = read_report(self.root / 'instance/replication-ad/report.json')
        self.assertEqual(sum(step['action'] == 'Summary' for step in report['attempt']['steps']), 1)
        self.assertTrue((self.root / 'data/replicacao.json').is_file())

    def test_runtime_guards_and_concurrent_cycles_do_not_start_a_collector(self):
        with patch.object(runtime, 'allowed_runtime', return_value=False), patch.object(runtime, 'collect') as collect:
            self.assertEqual(runtime.run_cycle()['state'], 'unavailable')
            collect.assert_not_called()
        directory = self.root / 'instance/replication-ad'
        directory.mkdir(parents=True)
        with patch.object(runtime, 'ROOT', self.root), patch.object(runtime, 'allowed_runtime', return_value=True), \
                _InterprocessFileLock(directory / 'cycle.lock', timeout=0), patch.object(runtime, 'collect') as collect:
            self.assertEqual(runtime.run_cycle()['state'], 'busy')
            collect.assert_not_called()

    def test_failed_attempt_preserves_report_snapshot_and_compatibility_cache(self):
        original = self.report()['snapshot']
        path = self.root / 'data/replicacao.json'
        path.parent.mkdir()
        path.write_text('previous', encoding='utf-8')
        with patch.object(runtime, 'ROOT', self.root), patch.object(runtime, 'allowed_runtime', return_value=True), \
                patch.object(collector, 'invoke_worker', return_value=collector.inconclusive('module_missing')), \
                patch.object(runtime, 'publish_compatibility') as publish:
            self.assertEqual(runtime.run_cycle()['state'], 'failed')
            publish.assert_not_called()
        self.assertEqual(read_report(self.root / 'instance/replication-ad/report.json')['snapshot'], original)
        self.assertEqual(path.read_text(encoding='utf-8'), 'previous')

    def test_manual_request_is_nonblocking_and_repeated_request_is_busy(self):
        worker = MagicMock()
        worker.is_alive.return_value = True
        with patch.object(runtime, 'ROOT', self.root), patch.object(runtime, '_worker', None), \
                patch.object(runtime, 'allowed_runtime', return_value=True), \
                patch.object(runtime.threading, 'Thread', return_value=worker), patch.object(runtime, 'run_cycle') as run:
            self.assertEqual(runtime.request_cycle()['state'], 'queued')
            self.assertEqual(runtime.request_cycle()['state'], 'busy')
            worker.start.assert_called_once()
            run.assert_not_called()
            self.assertTrue(runtime.collection_status()['active'])


if __name__ == '__main__':
    unittest.main()
