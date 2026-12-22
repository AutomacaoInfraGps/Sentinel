import json
import io
import os
from pathlib import Path
import tempfile
import threading
import subprocess
import time
import unittest
from unittest.mock import patch, Mock
import zipfile

from services.access_review_v1.runner import (
    AccessReviewRunnerError, _drain_details, _wait_with_progress, _windows_failure_message, cancellation_path, run_access_review, runner_status,
)
from services.access_review_v1.setup import initialize
from services.access_review_v1.settings import EVIDENCE_SLOTS, MODELS
from services.access_review_v1.notifications import load_access_review_notifications
from services.access_review_v1.queue import AccessReviewQueue


def document(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('[Content_Types].xml', '<Types/>')
        archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>')
        archive.writestr('word/_rels/document.xml.rels', '<Relationships/>')
        archive.writestr('padding', b'x' * 11000)


class AccessReviewRunnerTest(unittest.TestCase):
    def test_web_process_failure_reaches_front_with_sanitized_diagnostic(self):
        events = []
        manifest = self.root / 'credentials' / 'credentials.json'
        manifest.write_text('{}', encoding='utf-8')
        class Process:
            stdout = io.BytesIO(b'PRIVATE_OUTPUT')
            stderr = io.BytesIO(b"ModuleNotFoundError: No module named 'playwright'\nSECRET")
            def wait(self, timeout):
                return 1
        def spawn(command, **options):
            self.assertEqual(options['stdout'], subprocess.PIPE)
            self.assertEqual(options['stderr'], subprocess.PIPE)
            environment = options['env']
            work_root = Path(environment['SENTINEL_ACCESS_REVIEW_HOME'])
            self.assertNotEqual(work_root, self.root.resolve())
            self.assertFalse((work_root / 'credentials').exists())
            self.assertEqual(Path(environment['SENTINEL_ACCESS_REVIEW_CREDENTIAL_MANIFEST']), manifest.resolve())
            return Process()
        with patch('services.access_review_v1.runner.configuration_issues', return_value=[]):
            result = run_access_review('completa', audit_ids=['linux'], root=self.root,
                                       popen_factory=spawn, event=lambda *event: events.append(event),
                                       attribution={'trigger':'manual', 'requester':'pessoa'})
        self.assertFalse(result['success'])
        files = list((self.root / 'runtime').glob('*-collector-linux-1.json'))
        self.assertEqual(len(files), 1)
        payload = files[0].read_text(encoding='utf-8')
        self.assertEqual(json.loads(payload)['code'], 'COLLECTOR_DEPENDENCY_MISSING')
        self.assertTrue(json.loads(payload)['credential_manifest_present'])
        self.assertIn('COLLECTOR_DEPENDENCY_MISSING', str(events))
        self.assertIn(files[0].name, str(events))
        self.assertNotIn('SECRET', payload + str(events))
        self.assertNotIn('PRIVATE_OUTPUT', payload + str(events))

    def test_web_launch_failure_is_recorded_before_collector_can_start(self):
        events = []
        def spawn(command, **options):
            raise PermissionError(13, 'SECRET')
        with patch('services.access_review_v1.runner.configuration_issues', return_value=[]):
            result = run_access_review('completa', audit_ids=['firewalls'], root=self.root,
                                       popen_factory=spawn, event=lambda *event: events.append(event))
        self.assertFalse(result['success'])
        files = list((self.root / 'runtime').glob('*-collector-firewalls-1.json'))
        self.assertEqual(len(files), 1)
        payload = files[0].read_text(encoding='utf-8')
        self.assertEqual(json.loads(payload)['code'], 'ACCESS_DENIED')
        self.assertIn('ACCESS_DENIED', str(events))
        self.assertNotIn('SECRET', payload + str(events))

    def test_cancel_terminates_process_tree(self):
        from unittest.mock import Mock
        process = Mock()
        with patch('services.access_review_v1.runner._terminate_tree') as terminate:
            with self.assertRaisesRegex(AccessReviewRunnerError, 'interrompida'):
                _wait_with_progress(process, 60, Path('synthetic'), None, cancelled=lambda: True)
        terminate.assert_called_once_with(process)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        initialize(self.root)
        config = self.root / 'config' / 'auditorias.json'
        values = json.loads(config.read_text())
        values.update(tentativas=1, intervalo_segundos=0)
        config.write_text(json.dumps(values))
        for model in MODELS.values():
            document(self.root / 'modelos' / model)
        for area in ('linux', 'admanager', 'firewalls'):
            folder = {'linux':'Linux', 'admanager':'ADManager', 'firewalls':'Firewalls'}[area]
            evidence = self.root / 'dados' / 'evidencias' / folder
            evidence.mkdir(parents=True, exist_ok=True)
            for slot in EVIDENCE_SLOTS[area]:
                (evidence / f'{slot}.png').write_bytes(b'synthetic-image')
        firewall_result = self.root / 'dados' / 'execucoes' / 'Firewalls' / 'Resultado-AuditoriaFirewalls.json'
        firewall_result.parent.mkdir(parents=True, exist_ok=True)
        firewall_result.write_text('{"regionais": []}')
        linux_result = self.root / 'dados/execucoes/Linux/Dados-AuditoriaLinux.json'
        linux_result.parent.mkdir(parents=True, exist_ok=True)
        linux_result.write_text(json.dumps({'evidencias': {
            'zabbix': ['p005_1.png'], 'grafana': ['p023_1.png', 'p024_1.png']}}))

    def tearDown(self):
        self.temp.cleanup()

    def test_setup_preserves_local_configuration(self):
        target = self.root / 'config' / 'linux.json'
        target.write_text('{"zabbix_url":"custom"}')
        initialize(self.root)
        self.assertEqual(json.loads(target.read_text())['zabbix_url'], 'custom')

    def test_manual_remount_uses_isolated_home_and_keeps_source_documents(self):
        root=self.root
        produced=[]
        def spawn(command,**options):
            home=Path(options['env']['SENTINEL_ACCESS_REVIEW_HOME'])
            produced.append(home)
            class Process:
                def wait(self,timeout):
                    document(home/'dados/execucoes/ADManager/Revisao-admanager-20261020-123456-789.docx')
                    return 0
            return Process()
        result=run_access_review('somente_montagem',audit_ids=['admanager'],root=root,
            attribution={'trigger':'manual','requester':'pessoa'},popen_factory=spawn)
        self.assertTrue(result['success'])
        self.assertEqual(produced[0].parent,root.resolve()/'runtime/c')
        self.assertTrue((root/'runtime/r'/result['execution_id']/'manifest.json').is_file())
        self.assertEqual(len(list((root/'dados/documentos/RevisoesManuais').glob('*.zip'))),1)
        self.assertFalse((root/'dados/documentos'/result['execution_id']).exists())

    def test_missing_configuration_is_friendly_and_does_not_expose_values(self):
        status = runner_status(root=self.root, selected=['linux'])
        self.assertFalse(status['available'])
        self.assertIn('config/linux.json', str(status['issues']))
        self.assertNotIn(str(self.root), str(status))

    def test_remount_is_enabled_only_with_preserved_evidence(self):
        status = runner_status(root=self.root, selected=['admanager'], mode='somente_montagem')
        self.assertTrue(status['available'])
        (self.root / 'dados' / 'evidencias' / 'ADManager' / 'p003_1.png').unlink()
        status = runner_status(root=self.root, selected=['admanager'], mode='somente_montagem')
        self.assertFalse(status['available'])
        self.assertIn('revisão completa', str(status['issues']).lower())

    def test_internal_scripts_run_sequentially_and_publish_directly(self):
        commands = []
        events = []
        root = self.root
        class Process:
            def __init__(self, area):
                self.area = area
            def wait(self, timeout):
                folder = {'linux':'Linux','firewalls':'Firewalls'}[self.area]
                document(root / 'dados' / 'execucoes' / folder / f'Revisao-{self.area}-20261020-123456-789.docx')
                return 0
        def spawn(command, **options):
            commands.append(command)
            self.assertEqual(options['env']['SENTINEL_ACCESS_REVIEW_HOME'], str(root.resolve()))
            self.assertNotIn('Automacao-Auditoria', command[-1])
            return Process(command[command.index('-Area') + 1])
        result = run_access_review('somente_montagem', audit_ids=['linux','firewalls'], root=root,
                                   popen_factory=spawn, event=lambda *e: events.append(e))
        self.assertTrue(result['success'])
        self.assertEqual(len(commands), 2)
        self.assertEqual([e[0] for e in events if e[1] == 'completed'], ['linux','firewalls'])
        alerts = load_access_review_notifications(authorized=True, path=root / 'executions.sqlite3')
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]['severity'], 'success')

    def test_failure_after_collection_does_not_repeat_screenshots(self):
        config_path=self.root/'config/auditorias.json'
        config=json.loads(config_path.read_text());config['tentativas']=3
        config_path.write_text(json.dumps(config))
        class Process:
            def wait(self, timeout):
                Path(str(progress)+'.collected').write_text('OK')
                return 1
        def spawn(command,**options):
            nonlocal progress
            progress=options['env']['SENTINEL_ACCESS_REVIEW_PROGRESS_FILE']
            return Process()
        progress=None
        with patch('services.access_review_v1.runner.configuration_issues',return_value=[]):
            factory=Mock(side_effect=spawn)
            result=run_access_review('completa',audit_ids=['admanager'],root=self.root,popen_factory=factory)
        self.assertFalse(result['success'])  # Documento nao foi gerado: nao inventar sucesso.
        self.assertEqual(factory.call_count,1)
        notification=load_access_review_notifications(authorized=True,path=self.root/'executions.sqlite3')[0]
        self.assertEqual(notification['reviews'][0]['state'],'document')

    def test_ad_xlsx_continues_while_other_areas_capture_without_repeating_ad(self):
        root = self.root
        calls, values = [], []
        other_captures_done = threading.Event()
        desktop_marker = None
        windows_polls = 0
        windows_doc = root / 'dados/execucoes/ServidoresWindows/Revisao-Acessos-AD.docx'

        class Process:
            def __init__(self, area):
                self.area = area

            def poll(self):
                nonlocal windows_polls
                if self.area == 'windows':
                    windows_polls += 1
                    if windows_polls == 2:
                        desktop_marker.write_text('OK')
                    if not other_captures_done.is_set():
                        return None  # XLSX ainda consultando; as capturas ja podem continuar.
                    document(windows_doc)
                    return 2  # Falha do XLSX nao pode repetir as capturas do AD.
                folder = {'linux': 'Linux', 'admanager': 'ADManager'}[self.area]
                document(root / 'dados/execucoes' / folder / f'Revisao-{self.area}-20261112-123456-789.docx')
                if self.area == 'admanager':
                    other_captures_done.set()
                return 0

        def spawn(command, **options):
            nonlocal desktop_marker
            area = command[command.index('-Area') + 1]
            calls.append(area)
            if area == 'windows':
                desktop_marker = Path(options['env']['SENTINEL_ACCESS_REVIEW_PROGRESS_FILE'] + '.desktop-released')
            else:
                self.assertTrue(desktop_marker.is_file(), 'Outra GUI iniciou antes da liberacao da tela')
                self.assertGreaterEqual(windows_polls, 2)
                self.assertFalse(other_captures_done.is_set(), 'XLSX foi aguardado antes das demais capturas')
            return Process(area)

        config_path = root / 'config/auditorias.json'
        config = json.loads(config_path.read_text()); config['tentativas'] = 3
        config_path.write_text(json.dumps(config))
        with patch('services.access_review_v1.runner.configuration_issues', return_value=[]), \
             patch('services.access_review_v1.runner.ad_v2_documents', return_value=([windows_doc], {'Estado': 'GERADO_COM_PENDENCIAS'})), \
             patch('services.access_review_v1.runner.validate', return_value={'valido': True}):
            result = run_access_review('completa', audit_ids=['windows', 'linux', 'admanager'],
                root=root, popen_factory=spawn, progress=lambda percent, message: values.append(percent))
        self.assertFalse(result['success'])
        self.assertEqual(calls, ['windows', 'linux', 'admanager'])
        self.assertEqual(values, sorted(values))
        notification = load_access_review_notifications(authorized=True, path=root / 'executions.sqlite3')[0]
        self.assertEqual([row['id'] for row in notification['reviews']], ['windows', 'linux', 'admanager'])
        self.assertEqual([row['state'] for row in notification['reviews']], ['document', 'success', 'success'])

    def test_progress_uses_real_stage_file_and_never_moves_backwards(self):
        values = []
        root = self.root
        class Process:
            def poll(self):
                return 0
        def spawn(command, **options):
            progress_file = Path(options['env']['SENTINEL_ACCESS_REVIEW_PROGRESS_FILE'])
            progress_file.write_text('{"stage":"assembled","percent":96}')
            document(root / 'dados' / 'execucoes' / 'Linux' / 'Revisao-linux-20261020-123456-789.docx')
            return Process()
        result = run_access_review(
            'somente_montagem', audit_ids=['linux'], root=root, popen_factory=spawn,
            progress=lambda percent, message: values.append((percent, message)),
        )
        self.assertTrue(result['success'])
        self.assertEqual([value[0] for value in values], sorted(value[0] for value in values))
        self.assertTrue(any('validação' in message for _, message in values))

    def test_cancelling_parallel_batch_joins_and_terminates_both_collectors(self):
        execution_id = '550e8400-e29b-41d4-a716-446655440000'
        calls = []

        class Process:
            def poll(self):
                return None

        def spawn(command, **options):
            area = command[command.index('-Area') + 1]
            calls.append(area)
            if area == 'windows':
                Path(options['env']['SENTINEL_ACCESS_REVIEW_PROGRESS_FILE'] + '.desktop-released').write_text('OK')
            else:
                cancellation_path(self.root, execution_id).write_text('CANCEL')
            return Process()

        with patch('services.access_review_v1.runner.configuration_issues', return_value=[]), \
             patch('services.access_review_v1.runner._terminate_tree') as terminate:
            with self.assertRaisesRegex(AccessReviewRunnerError, 'interrompida'):
                run_access_review('completa', audit_ids=['windows', 'linux'], root=self.root,
                    popen_factory=spawn, execution_id=execution_id)
        self.assertEqual(calls, ['windows', 'linux'])
        self.assertEqual(terminate.call_count, 2)

    def test_windows_final_failure_explains_incomplete_capture(self):
        result = self.root / 'dados' / 'execucoes' / 'ServidoresWindows' / 'Resultado-Teste-Completo.json'
        result.parent.mkdir(parents=True, exist_ok=True)
        result.write_text(json.dumps({'etapas': {
            'Server Manager': 'OK', 'Bloco inicial': 'FALHA (1)', 'Regional sintetica': 'FALHA (1)'
        }}))
        message = _windows_failure_message(self.root, 0, True)
        self.assertIn('documento chegou a ser montado', message)
        self.assertIn('bloco inicial', message)
        self.assertIn('1 seção(ões)', message)
        self.assertNotIn('Regional sintetica', message)

    def test_five_regional_failures_skip_whole_area_retry(self):
        config_path = self.root / 'config' / 'auditorias.json'
        config = json.loads(config_path.read_text())
        config['tentativas'] = 2
        config_path.write_text(json.dumps(config))
        calls = []
        class Process:
            def poll(self):
                return 1
        def spawn(command, **options):
            calls.append(command)
            Path(options['env']['SENTINEL_ACCESS_REVIEW_PROGRESS_FILE']).write_text(
                '{"stage":"windows_aborted","percent":60}')
            return Process()
        events = []
        result = run_access_review('completa', audit_ids=['windows'], root=self.root,
                                   popen_factory=spawn, event=lambda *args: events.append(args))
        self.assertFalse(result['success'])
        self.assertEqual(len(calls), 1)
        self.assertTrue(any('cinco regionais' in event[2] for event in events))

    def test_detailed_events_keep_target_and_error_without_raw_exception(self):
        path = self.root / 'runtime' / 'synthetic.events.jsonl'
        path.write_text(json.dumps(dict(stage='Abrir janela', target='OU Exemplo',
            status='warning', error_type='TimeoutError', raw_error='SECRET_NEVER_DISPLAY')) + '\n')
        events = []
        offset = _drain_details(path, 0, lambda *args: events.append(args), 'windows')
        self.assertEqual(len(events), 1)
        self.assertIn('OU Exemplo', events[0][2])
        self.assertIn('[COLLECTION_TIMEOUT]', events[0][2])
        self.assertNotIn('SECRET_NEVER_DISPLAY', events[0][2])
        _drain_details(path, offset, lambda *args: events.append(args), 'windows')
        self.assertEqual(len(events), 1)

    def test_startup_failure_has_friendly_code_and_technical_location_without_raw_error(self):
        path = self.root / 'dados/execucoes/ServidoresWindows/Falha-Executor-AD.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'Codigo':'INPUT_FILE_MISSING', 'Etapa':'INICIALIZACAO_COLETOR_AD',
            'TipoExcecao':'ItemNotFoundException', 'IdErro':'PathNotFound', 'Script':'Descoberta-Dominio.ps1',
            'Linha':4, 'Mensagem':'SECRET_NEVER_DISPLAY'}), encoding='utf-8-sig')
        with self.assertLogs('services.access_review_v1.runner', level='WARNING') as captured:
            message = _windows_failure_message(self.root, 0, False)
        self.assertIn('[INPUT_FILE_MISSING]', message)
        self.assertIn('Descoberta-Dominio.ps1', ''.join(captured.output))
        self.assertIn('line=4', ''.join(captured.output))
        self.assertNotIn('SECRET_NEVER_DISPLAY', message + ''.join(captured.output))
        self.assertNotIn('[INPUT_FILE_MISSING]', _windows_failure_message(self.root, time.time_ns()+1_000_000_000, False))

    def test_failure_continues_next_area_and_does_not_accept_old_document(self):
        root = self.root
        document(root / 'dados' / 'execucoes' / 'Linux' / 'old.docx')
        called = []
        class Process:
            def wait(self, timeout):
                return 0
        def spawn(command, **options):
            called.append(command)
            return Process()
        result = run_access_review('somente_montagem', audit_ids=['linux','firewalls'], root=root, popen_factory=spawn)
        self.assertFalse(result['success'])
        self.assertEqual(len(called), 2)
        alerts = load_access_review_notifications(authorized=True, path=root / 'executions.sqlite3')
        self.assertEqual(alerts[0]['severity'], 'critical')
        self.assertTrue((root / 'dados' / 'evidencias' / 'Linux' / 'p005_1.png').exists())

    def test_successful_batch_cleans_pngs_only_after_final_validation(self):
        root = self.root
        class Process:
            def wait(self, timeout):
                document(root / 'dados' / 'execucoes' / 'Linux' / 'Revisao-linux-20261020-123456789.docx')
                return 0
        result = run_access_review('somente_montagem', audit_ids=['linux'], root=root,
                                  popen_factory=lambda *args, **kwargs: Process())
        self.assertTrue(result['success'])
        self.assertFalse((root / 'dados' / 'evidencias' / 'Linux' / 'p005_1.png').exists())
        self.assertTrue((root / 'dados' / 'documentos' / result['execution_id'] / 'manifest.json').exists())

    def test_rejects_invalid_area(self):
        with self.assertRaises(AccessReviewRunnerError):
            run_access_review('completa', audit_ids=['../arbitrary'], root=self.root)

    def test_timeout_terminates_capture_and_records_failure(self):
        class Process:
            def wait(self, timeout):
                raise subprocess.TimeoutExpired('synthetic', timeout)
        with patch('services.access_review_v1.runner._terminate_tree') as terminate:
            result = run_access_review('somente_montagem', audit_ids=['linux'], root=self.root,
                                       popen_factory=lambda *a, **k: Process())
        self.assertFalse(result['success'])
        terminate.assert_called_once()
        diagnostic=next((self.root/'runtime').glob('*-collector-linux-1.json'))
        self.assertEqual(json.loads(diagnostic.read_text(encoding='utf-8'))['code'],'COLLECTION_TIMEOUT')

    def test_queue_restores_pending_and_marks_interrupted_running(self):
        queue = AccessReviewQueue(root=self.root)
        from services.access_review_v1.persistence import JobStore
        store = JobStore(self.root)
        for job_id, state in [('interrupted', 'running'), ('pending', 'queued')]:
            store.save({'id': job_id, 'status': state, 'created_at': time.time(),
                        'meta': {'mode':'completa', 'audits':['linux']}})
        done = threading.Event()
        restored = []
        queue.start(lambda *args: done.set(), restore=lambda job: restored.append(job['id']))
        self.assertTrue(done.wait(5))
        queue.close()
        self.assertEqual(restored, ['pending'])
        self.assertEqual(store.get('interrupted')['status'], 'failed')
        self.assertEqual(store.get('pending')['status'], 'completed')

    def test_queue_refuses_another_request_until_current_execution_finishes(self):
        from services.access_review_v1.errors import ReviewBusyError
        queue = AccessReviewQueue(root=self.root)
        release = threading.Event()
        started = threading.Event()
        finished = threading.Event()
        def handler(job, mode, areas):
            started.set()
            release.wait(5)
            finished.set()
        try:
            queue.enqueue('1', 'completa', ['linux'], handler)
            self.assertTrue(started.wait(5))
            with self.assertRaises(ReviewBusyError):
                queue.enqueue('2', 'completa', ['linux'], handler)
            self.assertIsNone(queue.store.get('2'))
            release.set()
            self.assertTrue(finished.wait(5))
        finally:
            release.set()
            queue.close()


if __name__ == '__main__':
    unittest.main()
