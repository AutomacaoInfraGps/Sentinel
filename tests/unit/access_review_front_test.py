"""Integração do painel mínimo com estado real temporário; sem rede ou AD."""
import json
from pathlib import Path
import re
import shutil
import tempfile
import unittest
from unittest.mock import Mock, patch

from services.access_review_v1 import front_test
from services.access_review_v1.persistence import JobStore

ROOT = Path(__file__).resolve().parents[2]
BASE_URL = 'http://127.0.0.1:5099'


class FrontTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        (self.root / 'templates').mkdir()
        shutil.copyfile(ROOT / 'templates/revisao_acessos.html', self.root / 'templates/revisao_acessos.html')
        self.started = Mock()
        self.preflight = Mock(return_value=(None, None, None, 'DOMAIN\\svc'))
        self.app = front_test.create_app(self.root, 'DOMAIN\\operator', starter=self.started, preflight=self.preflight)
        self.a, self.b = self.app.test_client(), self.app.test_client()
        html = self.a.get('/revisao-acessos', base_url=BASE_URL).get_data(as_text=True)
        self.token = json.loads(re.search(r"headers.set\('X-Sentinel-Test',(.+?)\);", html).group(1))
        self.payload = {'mode': 'completa', 'audits': ['windows'], 'windows_output': 'ambos'}
        self.store = JobStore(self.root / 'instance/access_review')

    def post(self, path='/api/revisao-acessos/executions', payload=None):
        return self.a.post(path, json=self.payload if payload is None else payload,
                           base_url=BASE_URL, headers={'X-Sentinel-Test': self.token})

    def test_real_reservation_shared_authorship_and_busy(self):
        first = self.post()
        self.assertEqual(first.status_code, 202)
        identifier = first.get_json()['job_id']
        current = self.b.get('/api/revisao-acessos/active', base_url=BASE_URL).get_json()['job']
        self.assertEqual(current['meta']['requested_by'], 'DOMAIN\\operator')
        self.assertEqual(current['meta']['trigger'], 'manual')
        self.assertNotIn('_external_process', current['meta'])
        self.assertEqual(self.post().status_code, 409)
        self.started.assert_called_once_with(self.root, identifier)

    def test_cross_site_nonloopback_and_untrusted_host_cannot_start(self):
        self.assertEqual(self.a.post('/api/revisao-acessos/executions', json=self.payload, base_url=BASE_URL).status_code, 403)
        self.assertEqual(self.a.get('/', base_url='http://attacker.invalid:5099').status_code, 403)
        self.assertEqual(self.a.get('/', base_url=BASE_URL, environ_overrides={'REMOTE_ADDR': '10.0.0.2'}).status_code, 403)
        self.started.assert_not_called()

    def test_payload_cannot_spoof_requester_or_other_scopes(self):
        for extra in ({'requester':'Someone'}, {'audits':['linux']}, {'windows_output':'xlsx'}, {'mode':'somente_montagem'}):
            self.assertEqual(self.post(payload={**self.payload, **extra}).status_code, 400)
        self.started.assert_not_called()

    def test_vault_failure_is_sanitized_and_does_not_reserve(self):
        self.preflight.side_effect = RuntimeError('SECRET_MUST_NOT_LEAK')
        response = self.post()
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('SECRET_MUST_NOT_LEAK', response.get_data(as_text=True))
        self.assertIsNone(self.store.active())

    def test_persisted_warning_history_and_cancel(self):
        identifier = self.post().get_json()['job_id']
        self.assertEqual(self.post('/api/revisao-acessos/executions/'+identifier+'/cancel', {}).status_code, 202)
        self.assertTrue(front_test.cancellation_path(self.store.path.parent, identifier).exists())
        current = self.store.get(identifier)
        current.update(status='completed', message='Concluído com alertas')
        current['meta'].update(outcome='warning', execution_finished_at=current['created_at']+20)
        self.store.save(current)
        logs = self.b.get('/api/revisao-acessos/logs', base_url=BASE_URL).get_json()['logs']
        self.assertEqual(logs[0]['severity'], 'warning')
        self.assertEqual(logs[0]['requested_by'], 'DOMAIN\\operator')
        self.assertIsNone(self.store.active())

    def test_dispatch_uses_existing_job_and_checks_manual_document_author(self):
        identifier = self.post().get_json()['job_id']
        with patch.object(front_test, 'dispatch', return_value={'outcome':'warning'}) as dispatch, \
             patch.object(front_test, 'artifacts', return_value=dict.fromkeys(
                 ('footer_author_matches','footer_collection_time','both_documents_present','captures_present'), True)) as artifacts:
            front_test.execute_job(self.root, identifier)
        self.assertEqual(dispatch.call_args.args[0], identifier)
        self.assertFalse(dispatch.call_args.kwargs['request_consent'])
        self.assertEqual(artifacts.call_args.kwargs['author'], 'DOMAIN\\operator')
        report = json.loads((self.root / 'resultados-teste' / ('front-'+identifier) / 'Resultado-Front.json').read_text(encoding='utf-8'))
        self.assertTrue(report['technical_checks_passed'])
        self.assertEqual(report['outcome'], 'warning')
        self.assertFalse(report['success'])

    def test_uncertain_dispatch_preserves_reservation(self):
        identifier = self.post().get_json()['job_id']
        current = self.store.get(identifier)
        current['meta']['_automate'] = {'state':'dispatched','at':current['created_at']}
        self.store.save(current)
        with patch.object(front_test, 'dispatch', side_effect=RuntimeError('SECRET')):
            front_test.execute_job(self.root, identifier)
        self.assertEqual(self.store.get(identifier)['status'], 'running')
        report = (self.root / 'resultados-teste' / ('front-'+identifier) / 'Resultado-Front.json').read_text(encoding='utf-8')
        self.assertNotIn('SECRET', report)
        self.assertTrue(json.loads(report)['reservation_preserved'])


if __name__ == '__main__':
    unittest.main()
