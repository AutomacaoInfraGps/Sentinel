"""Metricas sem AD, capturas reais ou dados corporativos."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from services.access_review_v1.metrics import CaptureMetrics, sanitize_metrics
from services.access_review_v1.runner import _drain_details
from services.access_review_v1.notifications import store_audit_execution, load_access_review_notifications
from tests.unit.access_review_notifications_test import valid_payload


def event(kind, system='zabbix', second=0, **values):
    return {'occurred_at':f'2026-11-12T10:00:{second:02d}+00:00',
            'metric':dict(kind=kind,system=system,**values)}


class MetricsTest(unittest.TestCase):
    def test_counts_and_duration_across_retries_and_no_duplicate_finish(self):
        metrics = CaptureMetrics('linux')
        for item in [event('start'),event('capture_failed'),event('capture_ok'),event('finish',second=10),
                     event('start',second=20),event('capture_ok'),event('finish',second=25),event('finish',second=30)]:
            metrics.observe(item)
        result=metrics.close()['zabbix']
        self.assertEqual(result['captures_ok'],2)
        self.assertEqual(result['captures_failed'],1)
        self.assertEqual(result['attempts'],2)
        self.assertEqual(result['collection_seconds'],15)
        self.assertNotIn('grafana',metrics.close())

    def test_recollection_replaces_final_screenshots_but_keeps_failed_attempt(self):
        metrics=CaptureMetrics('firewalls')
        metrics.begin_attempt()
        for system,count in [('fortianalyzer',1),('fortimanager',2),('firewalls',50)]:
            metrics.observe(event('start',system))
            for _ in range(count): metrics.observe(event('capture_ok',system))
            metrics.observe(event('failed' if system=='firewalls' else 'finish',system,second=10))
        metrics.begin_attempt()
        for system,count in [('fortianalyzer',1),('fortimanager',2),('firewalls',50)]:
            metrics.observe(event('start',system,second=20))
            for _ in range(count): metrics.observe(event('capture_ok',system))
            metrics.observe(event('finish',system,second=30))
        result=metrics.close()
        self.assertEqual(sum(row['captures_ok'] for row in result.values()),53)
        self.assertEqual(sum(row['capture_attempts'] for row in result.values()),106)
        self.assertEqual(result['firewalls']['attempts'],2)
        self.assertEqual(result['firewalls']['failed_attempts'],1)
        self.assertEqual(result['firewalls']['errors'],1)
        self.assertEqual(result['firewalls']['metrics_version'],2)

    def test_capture_error_and_failed_system_do_not_count_same_failure_twice(self):
        metrics=CaptureMetrics('linux');metrics.begin_attempt()
        for item in [event('start'),event('capture_failed'),event('failed',second=3)]: metrics.observe(item)
        result=metrics.close()['zabbix']
        self.assertEqual(result['errors'],1)
        self.assertEqual(result['failed_attempts'],1)

    def test_interrupted_attempt_is_recorded_once(self):
        metrics=CaptureMetrics('linux');metrics.observe(event('start'))
        self.assertEqual(metrics.close()['zabbix']['failed_attempts'],1)
        self.assertEqual(metrics.close()['zabbix']['errors'],1)

    def test_regional_scope_is_not_confused_with_capture_count(self):
        metrics = CaptureMetrics('firewalls')
        for item in [event('scope','firewalls',count=4),event('region_time','firewalls',seconds=8),
                     event('region_time','firewalls',seconds=12),event('capture_ok','firewalls')]:
            metrics.observe(item)
        result = metrics.close()['firewalls']
        self.assertEqual(result['regions'],4)
        self.assertEqual(result['region_seconds'],20)
        self.assertEqual(result['captures_ok'],1)
        metrics.observe(event('capture_ok','windows'))
        self.assertNotIn('windows',metrics.close())

    def test_numeric_allowlist_rejects_secrets_invalid_values_and_huge_integers(self):
        self.assertEqual(sanitize_metrics({'zabbix':{'captures_ok':3,'captures_failed':True,
            'regions':2.5,'collection_seconds':float('nan'),'region_seconds':10**500,
            'password':'secret','path':'private'},'secret':{'captures_ok':1}}),{'zabbix':{'captures_ok':3}})
        self.assertIsNone(sanitize_metrics(None))

    def test_telemetry_is_drained_once_without_inflating_visible_events(self):
        metrics,report = CaptureMetrics('linux'),Mock()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'events.jsonl'
            path.write_text('\n'.join(json.dumps(row) for row in [event('capture_ok'),
                {'metric':{'system':'zabbix','kind':'start'}},
                {'stage':'Etapa real','status':'completed'}])+'\n',encoding='utf-8')
            offset = _drain_details(path,0,report,'linux',metrics)
            self.assertEqual(_drain_details(path,offset,report,'linux',metrics),offset)
        self.assertEqual(metrics.close()['zabbix']['captures_ok'],1)
        self.assertEqual(report.call_count,1)

    def test_metrics_persist_after_capture_cleanup_and_old_records_remain_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'executions.sqlite3'
            payload = valid_payload()
            payload['resumo']['auditorias'][0]['metrics']={'zabbix':{'captures_ok':8,'captures_failed':1,'password':'secret'}}
            store_audit_execution(payload,path=path)
            result = load_access_review_notifications(authorized=True,path=path)[0]
            self.assertEqual(result['metrics']['linux'],{'zabbix':{'captures_ok':8,'captures_failed':1}})
            self.assertNotIn('secret',json.dumps(result))
            old = valid_payload(execucao_id='old-record')
            store_audit_execution(old,path=path)
            results = load_access_review_notifications(authorized=True,path=path)
            self.assertIsNone(next(row for row in results if row['id']=='auditoria:old-record')['metrics']['linux'])

    def test_capture_records_failure_and_success_but_not_diagnostic_screenshots(self):
        from services.access_review_v1.automation.src import windows_evidence
        # The helper imports this top-level module in the collector's script environment.
        import sys
        sys.path.insert(0,str(Path(windows_evidence.__file__).parent))
        with patch.object(windows_evidence,'_capture_monitor') as capture, patch('access_review_progress.publish_metric') as publish:
            windows_evidence.capture_monitor(Mock(),Path('synthetic.png'),system='zabbix')
            publish.assert_called_once_with('zabbix','capture_ok')
            publish.reset_mock(); capture.side_effect=RuntimeError('synthetic')
            with self.assertRaises(RuntimeError):
                windows_evidence.capture_monitor(Mock(),Path('synthetic.png'),system='grafana')
            publish.assert_called_once_with('grafana','capture_failed')
            publish.reset_mock()
            with self.assertRaises(RuntimeError):
                windows_evidence.capture_monitor(Mock(),Path('diagnostic.png'))
            publish.assert_not_called()


if __name__=='__main__':
    unittest.main()
