"""Testa a rota real isolando a inicializacao operacional do web_config."""
import ast
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from queue import Full
from flask import Flask, jsonify, request
from services.access_review_v1.queue import AccessReviewStorageError


class AccessReviewApiTest(unittest.TestCase):
    def test_complete_web_and_mixed_reviews_dispatch_once_through_automate(self):
        import time
        source = Path(__file__).parents[2] / 'web_config.py'
        function = next(n for n in ast.parse(source.read_text(encoding='utf-8')).body
                        if isinstance(n, ast.FunctionDef) and n.name == '_run_access_review_job')
        result = {'success': True, 'outcome': 'success', 'message': 'OK'}
        local = Mock(return_value=result)
        namespace = {'app': Mock(), 'time': time, '_update_background_job': Mock(),
                     '_append_background_job_event': Mock(), '_restore_access_review_job': Mock(),
                     '_fail_background_job': Mock(), 'access_review_queue': Mock(),
                     '_complete_background_job': Mock(), 'AccessReviewRunnerError': RuntimeError,
                     'run_access_review': local,
                     '_get_background_job': Mock(return_value={'meta': {'windows_output': 'ambos'}})}
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), 'exec'), namespace)
        for audits in (['linux'], ['admanager'], ['firewalls'], ['windows', 'linux', 'admanager', 'firewalls']):
            with self.subTest(audits=audits), \
                 patch('services.access_review_v1.automate.enabled', return_value=True), \
                 patch('services.access_review_v1.automate.dispatch', return_value=result) as dispatch:
                namespace['_run_access_review_job']('test', 'completa', audits)
                dispatch.assert_called_once()
        local.assert_not_called()
        namespace['_fail_background_job'].assert_not_called()
        with patch('services.access_review_v1.automate.enabled', return_value=True), \
             patch('services.access_review_v1.automate.dispatch') as dispatch:
            namespace['_run_access_review_job']('test', 'somente_montagem', ['linux'])
            dispatch.assert_not_called()
        local.assert_called_once()

    def test_removed_persisted_review_does_not_reappear_from_memory(self):
        from threading import RLock
        source = Path(__file__).parents[2] / 'web_config.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_get_background_job')
        cache={'removed':{'kind':'revisao_acessos','meta':{'_persisted':True}}}
        namespace={'_cleanup_background_jobs':Mock(),'_background_jobs_lock':RLock(),
                   '_background_jobs':cache,'access_review_queue':Mock(store=Mock(get=Mock(return_value=None)))}
        exec(compile(ast.Module(body=[function],type_ignores=[]),str(source),'exec'),namespace)
        self.assertIsNone(namespace['_get_background_job']('removed'))
        self.assertNotIn('removed',cache)

    def test_new_review_id_matches_pad_uuid_format(self):
        from threading import RLock
        from uuid import UUID, uuid4
        import time
        source = Path(__file__).parents[2] / 'web_config.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_create_background_job')
        namespace={'_cleanup_background_jobs':Mock(),'_background_jobs_lock':RLock(),'_background_jobs':{},
                   'time':time,'uuid4':uuid4,'has_request_context':lambda:False}
        exec(compile(ast.Module(body=[function],type_ignores=[]),str(source),'exec'),namespace)
        identifier=namespace['_create_background_job']('revisao_acessos')
        self.assertEqual(identifier,str(UUID(identifier)))
    def test_cancelled_dispatch_is_not_reclassified_as_generic_collection_failure(self):
        import time
        source = Path(__file__).parents[2] / 'web_config.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_run_access_review_job')
        update, fail = Mock(), Mock()
        namespace = {'app':Mock(), 'time':time, '_update_background_job':update,
                     '_append_background_job_event':Mock(), '_restore_access_review_job':Mock(),
                     '_fail_background_job':fail, 'access_review_queue':Mock(),
                     '_complete_background_job':Mock(), 'AccessReviewRunnerError':RuntimeError}
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), 'exec'), namespace)
        for outcome in ('cancelled','interrupted'):
            with patch('services.access_review_v1.automate.enabled', return_value=True), \
                 patch('services.access_review_v1.automate.dispatch', return_value={'success':False,'outcome':outcome,'message':'Encerrada'}):
                namespace['_run_access_review_job']('test', 'completa', ['windows'])
            self.assertEqual(update.call_args.kwargs['meta']['outcome'], outcome)
        fail.assert_not_called()

    def test_event_total_survives_log_retention(self):
        from threading import RLock
        from datetime import datetime, timezone
        source = Path(__file__).parents[2] / 'web_config.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_append_background_job_event')
        job = {'meta': {'events': []}}
        namespace = {'_background_jobs_lock': RLock(), '_background_jobs': {'test': job},
                     '_persist_access_review_job': Mock(), 'app': Mock(), 'datetime': datetime,
                     'timezone': timezone, 'time': __import__('time')}
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), 'exec'), namespace)
        for _ in range(1240):
            namespace['_append_background_job_event']('test', 'windows', 'completed', 'Captura concluída.')
        self.assertEqual(job['meta']['event_count'], 1240)
        self.assertEqual(len(job['meta']['events']), 1000)

    def setUp(self):
        guard = patch('services.access_review_v1.service_account.is_service_requester', return_value=False)
        self.service_actor_guard = guard.start()
        self.addCleanup(guard.stop)
        self.app = Flask(__name__)
        self.enqueue = Mock(return_value=1)
        self.status = Mock(return_value={'available': True, 'issues': []})
        namespace = {
            'app': self.app, 'login_required': lambda f: f, 'request': request, 'jsonify': jsonify,
            'Full': Full, 'AccessReviewStorageError': AccessReviewStorageError, 'access_review_runner_status': self.status,
            '_create_background_job': Mock(return_value='job-1'), '_update_background_job': Mock(),
            '_enqueue_access_review': self.enqueue, '_append_background_job_event': Mock(),
            '_fail_background_job': Mock(),
            'current_user': Mock(get_id=Mock(return_value='TESTE\\solicitante')),
            'access_review_queue': Mock(store=Mock(manual_policy=Mock(return_value={'blocked':False}))),
        }
        source = Path(__file__).parents[2] / 'web_config.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        route = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'api_executar_revisao_acessos')
        exec(compile(ast.Module(body=[route], type_ignores=[]), str(source), 'exec'), namespace)
        self.client = self.app.test_client()

    def test_enqueues_selected_areas(self):
        response = self.client.post('/api/revisao-acessos/executions', json={'mode':'completa', 'audits':['linux','firewalls']})
        self.assertEqual(response.status_code, 202)
        self.enqueue.assert_called_once_with('job-1', 'completa', ['linux','firewalls'])
        created = self.app.view_functions['api_executar_revisao_acessos'].__globals__['_create_background_job']
        self.assertEqual(created.call_args.kwargs['meta']['attribution'], {'trigger':'manual','requester':'TESTE\\solicitante'})

    def test_server_selection_persisted_and_invalid_destinations_rejected(self):
        response = self.client.post('/api/revisao-acessos/executions', json={'mode':'completa','audits':['windows'],'windows_servers':['SRV01']})
        self.assertEqual(response.status_code, 202)
        created = self.app.view_functions['api_executar_revisao_acessos'].__globals__['_create_background_job']
        self.assertEqual(created.call_args.kwargs['meta']['windows_servers'], ['srv01'])
        response = self.client.post('/api/revisao-acessos/executions', json={'mode':'completa','audits':['windows'],'windows_servers':['http://untrusted']})
        self.assertEqual(response.status_code, 400)

    def test_monthly_priority_does_not_create_a_rejected_manual_ticket(self):
        namespace=self.app.view_functions['api_executar_revisao_acessos'].__globals__
        namespace['access_review_queue'].store.manual_policy.return_value={'blocked':True}
        response=self.client.post('/api/revisao-acessos/executions',json={'mode':'completa','audits':['linux']})
        self.assertEqual(response.status_code,409)
        self.assertEqual(response.get_json()['code'],'REVIEW_MONTHLY_PRIORITY')
        namespace['_create_background_job'].assert_not_called()

    def test_cannot_spoof_author_or_monthly_trigger(self):
        for field, value in (('attribution', {'trigger':'monthly','requester':None}),
                             ('requester','outro usuario'), ('trigger','monthly')):
            with self.subTest(field=field):
                response = self.client.post('/api/revisao-acessos/executions', json={
                    'mode':'completa','audits':['windows'],field:value})
                self.assertEqual(response.status_code, 400)
        self.enqueue.assert_not_called()

    def test_service_identity_cannot_become_public_requester(self):
        self.service_actor_guard.return_value = True
        response = self.client.post('/api/revisao-acessos/executions', json={'mode':'completa','audits':['windows']})
        self.assertEqual(response.status_code, 403)
        self.enqueue.assert_not_called()
        created = self.app.view_functions['api_executar_revisao_acessos'].__globals__['_create_background_job']
        created.assert_not_called()

    def test_accepts_only_known_windows_collection_outputs(self):
        response = self.client.post('/api/revisao-acessos/executions', json={
            'mode':'completa', 'audits':['windows'], 'windows_output':'xlsx'})
        self.assertEqual(response.status_code, 202)
        created = self.app.view_functions['api_executar_revisao_acessos'].__globals__['_create_background_job']
        self.assertEqual(created.call_args.kwargs['meta']['windows_output'], 'xlsx')
        for payload in (
            {'mode':'completa', 'audits':['windows'], 'windows_output':'desconhecido'},
            {'mode':'completa', 'audits':['linux'], 'windows_output':'xlsx'},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.client.post('/api/revisao-acessos/executions', json=payload).status_code, 400)

    def test_rejects_duplicates_and_arbitrary_names(self):
        for areas in ([], ['linux','linux'], ['arbitrary'], [123]):
            with self.subTest(areas=areas):
                response = self.client.post('/api/revisao-acessos/executions', json={'mode':'completa', 'audits':areas})
                self.assertEqual(response.status_code, 400)
        self.enqueue.assert_not_called()

    def test_regeneration_requires_original_execution_and_verified_evidence(self):
        response = self.client.post('/api/revisao-acessos/executions', json={
            'mode':'somente_montagem', 'audits':['linux']})
        self.assertEqual(response.status_code, 400)
        source = '550e8400-e29b-41d4-a716-446655440000'
        with patch('services.access_review_v1.recovery.recovery_available', return_value=False):
            response = self.client.post('/api/revisao-acessos/executions', json={
                'mode':'somente_montagem', 'audits':['linux'], 'source_execution_id': source})
        self.assertEqual(response.status_code, 409)
        self.enqueue.assert_not_called()
        with patch('services.access_review_v1.recovery.recovery_available', return_value=True):
            response = self.client.post('/api/revisao-acessos/executions', json={
                'mode':'somente_montagem', 'audits':['linux'], 'source_execution_id': source})
        self.assertEqual(response.status_code, 202)
        self.enqueue.assert_called_once_with('job-1', 'somente_montagem', ['linux'])

    def test_returns_configuration_issue_without_starting(self):
        self.status.return_value = {
            'available': False,
            'issues': ['Linux precisa de configuração.'],
            'diagnostics': [{'code':'area_config_invalid', 'area':'linux',
                             'message':'Linux precisa de configuração.',
                             'action':'Revise config/linux.json.'}],
        }
        response = self.client.post('/api/revisao-acessos/executions', json={'mode':'completa','audits':['linux']})
        self.assertEqual(response.status_code, 503)
        self.assertIn('config/linux.json', response.get_json()['issues'][0]['action'])
        self.enqueue.assert_not_called()

    def test_queue_limit_is_friendly(self):
        self.enqueue.side_effect = Full()
        response = self.client.post('/api/revisao-acessos/executions', json={'mode':'completa','audits':['linux']})
        self.assertEqual(response.status_code, 429)

    def test_busy_execution_is_conflict_and_does_not_enqueue_again(self):
        from services.access_review_v1.errors import ReviewBusyError
        self.enqueue.side_effect = ReviewBusyError()
        response = self.client.post('/api/revisao-acessos/executions', json={'mode':'completa','audits':['linux']})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()['code'], 'REVIEW_BUSY')

    def test_rejects_unknown_fields_and_excessive_request_size(self):
        response = self.client.post('/api/revisao-acessos/executions', json={
            'mode':'completa','audits':['linux'],'command':'arbitrary-command'})
        self.assertEqual(response.status_code, 400)
        response = self.client.post('/api/revisao-acessos/executions', data=b' ' * 8193,
                                    content_type='application/json')
        self.assertEqual(response.status_code, 413)
        response = self.client.post('/api/revisao-acessos/executions',
                                    data=b'{"mode":"' + b' ' * 8193 + b'completa","audits":["linux"]}',
                                    content_type='application/json',
                                    environ_overrides={'CONTENT_LENGTH':'', 'wsgi.input_terminated':True})
        self.assertEqual(response.status_code, 413)
        self.enqueue.assert_not_called()

    def test_page_moves_document_recovery_to_execution_history(self):
        source = (Path(__file__).parents[2] / 'templates' / 'revisao_acessos.html').read_text(encoding='utf-8')
        self.assertIn('id="statusHelpButton"', source)
        self.assertNotIn('name="executionMode"', source)
        self.assertIn('Gerar documentos novamente', source)
        self.assertIn('source_execution_id:sourceId', source)
        self.assertEqual(source.count('class="review-state-legend"'), 1)
        self.assertIn('class="execution-actions"', source)
        self.assertIn('id="selectedAuditCount"', source)
        self.assertIn('id="windowsOutput"', source)
        self.assertIn('windows_output:', source)
        self.assertIn('Os modelos (DOCX) dos relatórios não foram encontrados:', source)
        self.assertNotIn('<select id="executionMode"', source)
        self.assertNotIn('auditoria', source.casefold())
        self.assertIn('.execution-event.retry', source)
        self.assertIn('.execution-event.completed', source)


if __name__ == '__main__':
    unittest.main()
