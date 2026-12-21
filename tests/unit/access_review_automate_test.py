import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4
from services.access_review_v1.persistence import JobStore, public_job
from services.access_review_v1.run_automate import execute
from services.access_review_v1.automate import configuration, dispatch
from services.access_review_v1.windows_sessions import Session, SessionError
from services.access_review_v1.runner import cancellation_path


class AutomateTest(unittest.TestCase):
    def setUp(self):
        for target in ('services.access_review_v1.automate.start_watchdog', 'services.access_review_v1.run_automate.start_watchdog'):
            mocked = patch(target)
            mocked.start()
            self.addCleanup(mocked.stop)
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.store = JobStore(self.root)
        self.id = str(uuid4())
        self.job = {'id': self.id, 'kind': 'revisao_acessos', 'status': 'running', 'created_at': time.time(),
                    'meta': {'mode': 'completa', 'audits': ['windows'], 'windows_output': 'ambos',
                             'attribution': {'trigger': 'manual', 'requester': 'pessoa'},
                             '_automate': {'state': 'dispatched', 'at': time.time()}}}
        self.store.claim(self.job)

    def test_warning_is_completed_without_approving_and_duplicate_never_runs(self):
        result = {'success': False, 'outcome': 'warning', 'message': 'Concluída com alertas.'}
        def run(mode, **kwargs):
            self.assertEqual(kwargs['attribution']['requester'], 'pessoa')
            kwargs['progress'](50, 'Coletando')
            kwargs['event']('windows', 'warning', 'Servidor indisponível')
            return result
        with patch('services.access_review_v1.run_automate.run_access_review', side_effect=run) as runner:
            self.assertEqual(execute(self.id, self.root), 2)
            with self.assertRaises(ValueError):
                execute(self.id, self.root)
            self.assertEqual(runner.call_count, 1)
        stored = self.store.get(self.id)
        self.assertEqual(stored['status'], 'completed')
        self.assertEqual(stored['meta']['event_count'], 1)
        self.assertIn('occurred_at', stored['meta']['events'][0])
        self.assertFalse(stored['result']['success'])
        self.assertEqual(public_job(stored)['meta']['outcome'], 'warning')
        self.assertNotIn('_automate', public_job(stored)['meta'])

    def test_cancelled_or_expired_reservation_never_launches(self):
        for cancelled in (False, True):
            self.job['meta']['_automate']['at'] = time.time() if cancelled else time.time() - 601
            self.store.save(self.job)
            if cancelled:
                path = cancellation_path(self.root, self.id)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            with patch('services.access_review_v1.run_automate.run_access_review') as runner:
                with self.assertRaises(ValueError):
                    execute(self.id, self.root)
                runner.assert_not_called()

    def test_executor_exception_is_failed_and_does_not_leak_secret(self):
        with patch('services.access_review_v1.run_automate.run_access_review', side_effect=OSError('SENHA_TESTE')):
            self.assertEqual(execute(self.id, self.root), 1)
        stored = self.store.get(self.id)
        self.assertEqual(stored['status'], 'failed')
        self.assertNotIn('SENHA_TESTE', json.dumps(stored))

    def test_executor_accepts_each_web_area_and_mixed_batch(self):
        for audits in (['linux'], ['admanager'], ['firewalls'], ['windows', 'linux', 'admanager', 'firewalls']):
            with self.subTest(audits=audits):
                self.job['status'] = 'running'
                self.job['meta']['audits'] = audits
                self.job['meta']['_automate'] = {'state': 'dispatched', 'at': time.time()}
                self.store.save(self.job)
                with patch('services.access_review_v1.run_automate.run_access_review',
                           return_value={'success': True, 'outcome': 'success', 'message': 'OK'}) as runner:
                    self.assertEqual(execute(self.id, self.root), 0)
                self.assertEqual(runner.call_args.kwargs['audit_ids'], audits)
                self.assertEqual(runner.call_args.kwargs['attribution']['requester'], 'pessoa')

    def test_invalid_pad_scopes_do_not_launch_collectors(self):
        for audits in ([], ['other'], ['linux', 'linux'], 'linux', [None], None):
            with self.subTest(audits=audits):
                self.job['status'] = 'running'
                self.job['meta']['audits'] = audits
                self.job['meta']['_automate'] = {'state': 'dispatched', 'at': time.time()}
                self.store.save(self.job)
                with patch('services.access_review_v1.run_automate.run_access_review') as runner:
                    self.assertEqual(execute(self.id, self.root), 1)
                runner.assert_not_called()

    def test_backend_dispatch_and_worker_share_the_reserved_job(self):
        self.job['meta']['audits'] = ['windows', 'linux', 'admanager', 'firewalls']
        self.store.save(self.job)
        with patch('services.access_review_v1.automate.configuration', return_value=('tenant', 'client', 'url', 'DOMAIN\\svc')), \
             patch('services.access_review_v1.automate.WindowsSessions') as provider, \
             patch('services.access_review_v1.automate.trigger') as trigger, \
             patch('services.access_review_v1.run_automate.run_access_review',
                   return_value={'success': True, 'outcome': 'success', 'message': 'OK'}) as runner:
            provider.return_value.sessions.return_value = [Session(7, 'DOMAIN\\svc', 4, 2, 1)]
            trigger.side_effect = lambda job_id, config: execute(job_id, self.root)
            result = dispatch(self.id, self.root, lambda *args: None, lambda: False)
            self.assertTrue(result['success'])
            self.assertEqual(runner.call_args.kwargs['audit_ids'], ['windows', 'linux', 'admanager', 'firewalls'])
            trigger.assert_called_once()
            provider.return_value.disconnect.assert_not_called()

    def test_restart_does_not_release_a_dispatched_job(self):
        self.store.interrupt_running()
        self.assertEqual(self.store.active()['id'], self.id)

    def test_operator_cancellation_is_distinct_from_failure(self):
        def run(*args, **kwargs):
            path = cancellation_path(self.root, self.id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
            raise RuntimeError('Interrompido pelo operador')
        with patch('services.access_review_v1.run_automate.run_access_review', side_effect=run):
            self.assertEqual(execute(self.id, self.root), 0)
        current = self.store.get(self.id)
        self.assertEqual(current['meta']['outcome'], 'cancelled')
        self.assertFalse(current['result']['success'])

    def test_dispatch_observes_executor_death_even_without_page_polling(self):
        def stopped(job_id, config):
            job = self.store.get(job_id)
            import os, psutil
            job['meta']['_automate'] = {'state':'executing','process':{'pid':os.getpid(),'created':psutil.Process().create_time()-1000}}
            self.store.save(job)
        with patch('services.access_review_v1.automate.configuration', return_value=(None,None,None,'DOMAIN\\svc')), \
             patch('services.access_review_v1.automate.WindowsSessions') as provider, \
             patch('services.access_review_v1.automate.trigger', side_effect=stopped):
            provider.return_value.sessions.return_value = [Session(7,'DOMAIN\\svc',4,2,1)]
            result = dispatch(self.id, self.root, lambda *args:None, lambda:False)
        self.assertEqual(result['outcome'], 'interrupted')
        self.assertEqual(result['code'], 'AUTOMATE_EXECUTOR_STOPPED')

    def test_http_config_rejects_unsigned_or_untrusted_destinations(self):
        env = {'SENTINEL_AUTOMATE_TENANT_ID': str(uuid4()), 'SENTINEL_AUTOMATE_CLIENT_ID': str(uuid4()),
               'SENTINEL_AUTOMATE_WINDOWS_ACCOUNT': 'DOMAIN\\svc'}
        for url in ('http://example.com', 'https://example.com', 'https://x.logic.azure.com/path?sig=secret'):
            with patch.dict('os.environ', {**env, 'SENTINEL_AUTOMATE_URL': url}), self.assertRaises(SessionError):
                configuration()
        with patch.dict('os.environ', {**env, 'SENTINEL_AUTOMATE_URL': 'https://x.logic.azure.com/path'}):
            self.assertEqual(configuration()[3], 'DOMAIN\\svc')


if __name__ == '__main__':
    unittest.main()
