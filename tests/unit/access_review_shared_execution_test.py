import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import psutil
from services.access_review_v1.persistence import JobStore, public_job
from services.access_review_v1.errors import ReviewBusyError, failure_code


def job(identifier, monthly=False):
    return dict(id=identifier, kind='revisao_acessos', created_at=time.time(), status='running' if monthly else 'queued',
                meta={'attribution': {'trigger':'monthly','requester':None} if monthly else {'trigger':'manual','requester':'solicitante'},
                      **({'_external_process': {'pid':os.getpid(), 'created':psutil.Process().create_time()}} if monthly else {})})


class SharedExecutionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_manual_and_monthly_compete_atomically_between_independent_connections(self):
        barrier = threading.Barrier(2)
        def submit(monthly):
            store = JobStore(self.root)
            barrier.wait()
            try:
                if monthly:
                    store.claim(job('monthly', True))
                else:
                    store.enqueue(job('manual'), exclusive=True)
                return 'accepted'
            except ReviewBusyError:
                return 'busy'
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(submit, value) for value in (False, True)]
            self.assertCountEqual([future.result() for future in futures], ['accepted', 'busy'])

    def test_monthly_cannot_start_over_pending_manual_request(self):
        store = JobStore(self.root)
        store.enqueue(job('manual'), exclusive=True)
        with self.assertRaises(ReviewBusyError):
            store.claim(job('monthly', True))
        self.assertFalse(store.claim(job('manual')))

    def test_monthly_persists_across_web_worker_start_and_releases_after_completion(self):
        store = JobStore(self.root)
        monthly = job('monthly', True)
        store.claim(monthly)
        store.interrupt_running()
        self.assertEqual(store.active()['id'], 'monthly')
        self.assertEqual(public_job(store.active())['meta']['requested_by'], 'Sentinel')
        monthly['status'] = 'completed'
        store.save(monthly)
        store.enqueue(job('next'), exclusive=True)
        self.assertEqual(store.active()['id'], 'next')

    def test_dead_external_executor_is_recovered_but_access_denied_is_not_assumed_dead(self):
        store = JobStore(self.root)
        store.claim(job('monthly', True))
        with patch('psutil.Process', side_effect=psutil.AccessDenied()):
            self.assertIsNotNone(store.active())
        with patch('psutil.Process', side_effect=psutil.NoSuchProcess(123)):
            self.assertIsNone(store.active())
        self.assertEqual(store.get('monthly')['status'], 'failed')

    def test_known_codes_have_friendly_categories(self):
        for raw, expected in [('FOCO_DA_JANELA_SISTEMA_NAO_CONFIRMADO','DESKTOP_LAYOUT'),
                              ('FALHA_PSRemotingTransportException','REMOTE_CONNECTION'),
                              ('ADMINISTRADOR_NAO_IDENTIFICADO','PRINCIPAL_UNRESOLVED'),
                              ('CAPTURA_INDISPONIVEL_SEM_DESKTOP_VALIDADO','DESKTOP_UNAVAILABLE'),
                              ('NOVO_CODIGO','COLLECTION_FAILED')]:
            self.assertEqual(failure_code(raw), expected)


if __name__ == '__main__':
    unittest.main()
