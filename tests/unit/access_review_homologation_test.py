import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import subprocess
from zipfile import ZipFile
import unittest
from unittest.mock import Mock, patch
from services.access_review_v1.security_test import cancellation_check
from services.access_review_v1 import security_test
from services.access_review_v1.windows_sessions import Session
from tests.manual.access_review_isolated_ui import create_app

ROOT = Path(__file__).resolve().parents[2]


class HomologationTest(unittest.TestCase):
    def test_interface_is_isolated_shared_and_distinguishes_alerts(self):
        with patch('tests.manual.access_review_isolated_ui.Thread'):
            app = create_app(ROOT)
            a, b = app.test_client(), app.test_client()
            self.assertEqual(a.get('/revisao-acessos?user=operador.a').status_code, 200)
            self.assertEqual(b.get('/revisao-acessos?user=operador.b').status_code, 200)
            started = a.post('/api/revisao-acessos/executions', json={'audits': ['windows']})
            identifier = started.get_json()['job_id']
            self.assertEqual(started.status_code, 202)
            self.assertEqual(b.get('/api/revisao-acessos/active').get_json()['job']['meta']['requested_by'], 'operador.a')
            self.assertEqual(b.post('/api/revisao-acessos/executions', json={}).status_code, 409)
            a.post('/qa/control', json={'action': 'warning'})
            finished = b.get('/api/background-jobs/' + identifier).get_json()['job']
            self.assertEqual(finished['status'], 'completed')
            self.assertEqual(finished['meta']['outcome'], 'warning')
            self.assertIsNone(a.get('/api/revisao-acessos/active').get_json()['job'])
            a.post('/qa/control', json={'action': 'offline'})
            self.assertEqual(b.get('/api/revisao-acessos/active').status_code, 503)
            a.post('/qa/control', json={'action': 'online'})
            a.post('/qa/control', json={'action': 'monthly'})
            self.assertEqual(b.get('/api/revisao-acessos/active').get_json()['job']['meta']['requested_by'], 'Sentinel')

    def test_cancel_test_never_calls_the_real_disconnect(self):
        target = Session(2, 'DOMAIN\\target', 0, 2, 100)
        other = Session(6, 'DOMAIN\\other', 0, 2, 200)
        provider = Mock()
        provider.sessions.return_value = [target, other]
        provider.ask_result.return_value = 6
        elapsed = [0]
        def sleep(seconds):
            import time
            elapsed[0] += seconds
            time.sleep(.001)
        result = cancellation_check(provider, target, 'DOMAIN\\svc', 'requester',
                                    clock=lambda: elapsed[0], sleep=sleep)
        self.assertTrue(result['yes_received'])
        self.assertTrue(result['timer_was_armed'])
        self.assertTrue(result['timers_cancelled'])
        self.assertTrue(result['target_still_active'])
        self.assertFalse(result['disconnect_attempts'])
        provider.disconnect.assert_not_called()

    def test_security_continues_after_enforced_expiry_but_reports_warning_and_hides_synthetic_output(self):
        import io
        from contextlib import redirect_stdout
        target = Session(2, 'DOMAIN\\target', 0, 2, 100)
        observer = Session(6, 'DOMAIN\\observer', 0, 2, 200)
        provider = Mock()
        provider.sessions.return_value = [target, observer]
        tested = Mock(testsRun=56, failures=[], errors=[])
        tested.wasSuccessful.return_value = True
        def regressions(*args):
            print('SYNTHETIC_MESSAGES_NOT_REAL')
            return tested
        def refusal(*args, evidence=None, **kwargs):
            evidence.update(no_received=True, no_response_expired=True, timeout_not_early=True,
                            sessions_unchanged=True, native_api_stalled=True, native_timeout_confirmed=False)
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(security_test.unittest.TextTestRunner, 'run', side_effect=regressions), \
             patch.object(security_test, 'WindowsSessions', return_value=provider), \
             patch.object(security_test, 'refusal_phase', side_effect=refusal), \
             patch.object(security_test, 'cancellation_check', return_value={
                 'yes_received': True, 'timer_was_armed': True, 'timers_cancelled': True,
                 'target_still_active': True, 'disconnect_attempts': []}) as cancellation, \
             redirect_stdout(io.StringIO()) as stdout:
            root = Path(folder)
            self.assertEqual(security_test.run(root, [target.account, observer.account], target.account, 'DOMAIN\\svc'), 2)
            report_path = next((root / 'resultados-teste').glob('*/Resultado-Seguranca.json'))
            report = json.loads(report_path.read_text(encoding='utf-8'))
            self.assertNotIn('SYNTHETIC_MESSAGES_NOT_REAL', stdout.getvalue())
            self.assertIn('SYNTHETIC_MESSAGES_NOT_REAL', report_path.with_name('Regressoes.log').read_text())
        cancellation.assert_called_once()
        self.assertTrue(report['checks_passed'])
        self.assertEqual(report['outcome'], 'warning')
        self.assertFalse(report['success'])
        self.assertFalse(report['refusal']['native_timeout_confirmed'])

    def test_two_stable_packages_without_private_data_or_build_directories(self):
        tools_dir = str(ROOT / 'tools/manual')
        sys.path.insert(0, tools_dir)
        try:
            import build_access_review_homologation as builder
            from build_rigel_test_package import SECURITY_TESTS
            from services.access_review_v1.security_test import MODULES
            self.assertEqual(SECURITY_TESTS, MODULES)
            with tempfile.TemporaryDirectory(dir=ROOT / 'output') as folder:
                output = Path(folder)
                first = builder.consolidated(output)
                second = builder.consolidated(output)
                self.assertEqual([p['file'] for p in first['packages']], [p['file'] for p in second['packages']])
                self.assertEqual(len(list(output.glob('*.zip'))), 2)
                self.assertFalse(any(path.is_dir() for path in output.iterdir()))
                self.assertEqual(len(json.loads((output / 'Pacotes.json').read_text())['packages']), 2)
                extracted = output / 'isolated'
                with ZipFile(output / 'Sentinel-Homologacao-Rigel.zip') as package:
                    package.extractall(extracted)
                package_root = extracted / 'Sentinel-Homologacao-Rigel'
                code = ('import sys,unittest;sys.path.insert(0,sys.argv[1]);'
                        'from services.access_review_v1.front_test import create_app;'
                        'from pathlib import Path;assert (Path(sys.argv[1])/"templates/revisao_acessos.html").is_file();'
                        'from services.access_review_v1.security_test import MODULES;'
                        'suite=unittest.TestLoader().loadTestsFromNames(["tests.unit."+name for name in MODULES]);'
                        'result=unittest.TextTestRunner().run(suite);sys.exit(not result.wasSuccessful())')
                # Supervisor real em pacote extraído, encerrando apenas um subprocesso
                # de espera criado aqui. Não consulta AD, cofre, nuvem ou sessões RDP.
                supervisor_code = '''
import json,subprocess,sys,time
from uuid import uuid4
import psutil
from services.access_review_v1.settings import DATA_ROOT
from services.access_review_v1.persistence import JobStore
from services.access_review_v1.watchdog import start_watchdog
identifier=str(uuid4())
config=DATA_ROOT/'config'
config.mkdir(parents=True,exist_ok=True)
(config/'auditorias.json').write_text(json.dumps({'areas':['windows'],'automate_execution_timeout_seconds':60,'automate_stop_grace_seconds':5}),encoding='utf-8')
child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)','services.access_review_v1.run_automate','--execution-id',identifier])
try:
 store=JobStore(DATA_ROOT)
 store.claim({'id':identifier,'kind':'revisao_acessos','status':'running','created_at':time.time()-61,'meta':{'attribution':{'trigger':'manual','requester':'teste'},'_automate':{'state':'executing','process':{'pid':child.pid,'created':psutil.Process(child.pid).create_time()}}}})
 start_watchdog(identifier)
 child.wait(timeout=15)
 current=store.refresh(identifier)
 assert current['result']['code']=='REVIEW_TIMEOUT',current
 assert current['meta']['outcome']=='interrupted',current
finally:
 if child.poll() is None:
  child.kill()
  child.wait(timeout=5)
'''
                native = subprocess.run([sys.executable, '-B', '-c', supervisor_code], cwd=package_root,
                                        capture_output=True, text=True, errors='replace', timeout=30)
                self.assertEqual(native.returncode, 0, native.stdout + native.stderr)
                result = subprocess.run([sys.executable, '-B', '-c', code, str(package_root)],
                                        cwd=package_root, capture_output=True, text=True, errors='replace', timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        finally:
            sys.path.remove(tools_dir)


if __name__ == '__main__':
    unittest.main()
