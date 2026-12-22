import ctypes
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from services.access_review_v1.attribution import manual_attribution, monthly_attribution, validate_attribution, attribution_author
from services.access_review_v1.service_account import REFERENCES, ServiceAccountError, WindowsLogonProcess, service_credentials, start_ad_service_process


class AttributionTest(unittest.TestCase):
    def test_queue_restores_the_authenticated_requester(self):
        from services.access_review_v1.persistence import JobStore
        with tempfile.TemporaryDirectory() as folder:
            context = manual_attribution('TESTE\\pessoa')
            job = {'id':'teste-autoria','created_at':time.time(),'status':'queued',
                   'meta':{'mode':'completa','audits':['windows'],'attribution':context}}
            JobStore(Path(folder)).enqueue(job)
            restored = JobStore(Path(folder)).next_pending()
            self.assertEqual(restored['meta']['attribution'], context)

    def test_manual_and_monthly_have_distinct_owners(self):
        self.assertEqual(attribution_author(manual_attribution('TESTE\\pessoa')), 'TESTE\\pessoa')
        self.assertEqual(monthly_attribution(), {'trigger': 'monthly', 'requester': None})
        self.assertEqual(attribution_author(monthly_attribution()), 'Sentinel')
        for value in ({'trigger':'monthly','requester':'outra pessoa'}, {'trigger':'manual','requester':None},
                      {'trigger':'manual','requester':'pessoa\nforjada'}, {'trigger':'manual','requester':'x'*161},
                      {'trigger':'manual','requester':'pessoa','password':'nao aceito'}, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_attribution(value)

    def test_metadata_does_not_use_executor_as_author(self):
        from services.access_review_v1.automation.src.document_metadata import collection_metadata
        for context in (manual_attribution('TESTE\\pessoa'), monthly_attribution()):
            with patch.dict('os.environ', {'SENTINEL_ACCESS_REVIEW_TRIGGER':context['trigger'],
                            'SENTINEL_ACCESS_REVIEW_REQUESTER':context['requester'] or ''}):
                result = collection_metadata()
            self.assertEqual(result['responsavel'], attribution_author(context))


class ServiceAccountTest(unittest.TestCase):
    def test_vault_permission_failure_has_safe_specific_code(self):
        vault = Mock()
        vault.get_many.side_effect = PermissionError('CAMINHO_PRIVADO_SENTINELA')
        with self.assertRaises(ServiceAccountError) as caught:
            service_credentials(vault)
        self.assertEqual(caught.exception.code, 'VAULT_ACCESS_DENIED')
        self.assertNotIn('CAMINHO_PRIVADO_SENTINELA', str(caught.exception))
        self.assertTrue(caught.exception.__suppress_context__)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.username = 'TESTE\\svc.ad'
        self.password = 'SEGREDO_SINTETICO_NAO_REAL'
        self.vault = Mock()
        self.vault.get_many.return_value = dict(zip(REFERENCES, (self.username, self.password)))
        self.env = {'SENTINEL_ACCESS_REVIEW_HOME':str(self.root),
                    'SENTINEL_ACCESS_REVIEW_CODE':str(self.root / 'code'),
                    'SENTINEL_ACCESS_REVIEW_PYTHON':'python.exe',
                    'SENTINEL_ACCESS_REVIEW_TRIGGER':'manual',
                    'SENTINEL_ACCESS_REVIEW_REQUESTER':'TESTE\\pessoa',
                    'SENTINEL_ACCESS_REVIEW_PROGRESS_FILE':str(self.root / 'runtime/progress.json'),
                    'SENTINEL_AD_LOCAL_GPO_ID':'11111111-1111-1111-1111-111111111111',
                    'USERPROFILE':'PERFIL_DO_SENTINEL_NAO_HERDAR',
                    'SENHA_OUTRO_MODULO':'NAO_REPASSAR'}
        self.command = ['powershell.exe','-File','execute.ps1','-Area','windows','-SaidaAD','ambos']

    def test_only_private_native_call_receives_credentials(self):
        factory = Mock(return_value=Mock())
        process = start_ad_service_process(self.command, cwd=self.root, env=self.env, store=self.vault, process_factory=factory)
        args = factory.call_args.args
        self.assertEqual(args[1:3], (self.username, self.password))
        self.assertNotIn(self.username, str(args[0]))
        self.assertNotIn(self.password, str(args[0]))
        body = process.context_path.read_text(encoding='utf-8')
        self.assertNotIn(self.username, body)
        self.assertNotIn(self.password, body)
        self.assertNotIn('USERPROFILE', body)
        self.assertNotIn('SENHA_OUTRO_MODULO', body)
        context = json.loads(body)
        self.assertEqual(context['env']['SENTINEL_ACCESS_REVIEW_REQUESTER'], 'TESTE\\pessoa')
        self.assertEqual(context['env']['SENTINEL_AD_LOCAL_GPO_ID'], self.env['SENTINEL_AD_LOCAL_GPO_ID'])
        self.assertEqual(context['identity_hash'], hashlib.sha256(self.username.lower().encode()).hexdigest())

    def test_missing_credential_or_attribution_never_starts_other_identity(self):
        factory = Mock()
        self.vault.get_many.return_value = {}
        with self.assertRaises(ServiceAccountError):
            start_ad_service_process(self.command, cwd=self.root, env=self.env, store=self.vault, process_factory=factory)
        factory.assert_not_called()
        self.vault.get_many.return_value = dict(zip(REFERENCES, (self.username, self.password)))
        for requester in ('', self.username, 'svc.ad'):
            self.env['SENTINEL_ACCESS_REVIEW_REQUESTER'] = requester
            with self.subTest(requester=requester), self.assertRaises((ServiceAccountError, ValueError)):
                start_ad_service_process(self.command, cwd=self.root, env=self.env, store=self.vault, process_factory=factory)
        factory.assert_not_called()

    def test_failure_cleans_context_and_hides_native_error(self):
        factory = Mock(side_effect=OSError(self.username + ' ' + self.password))
        with self.assertRaises(ServiceAccountError) as caught:
            start_ad_service_process(self.command, cwd=self.root, env=self.env, store=self.vault, process_factory=factory)
        self.assertNotIn(self.password, str(caught.exception))
        self.assertNotIn(self.username, str(caught.exception))
        self.assertEqual(list((self.root/'runtime').glob('ad-context-*.json')), [])

    def test_monthly_context_has_no_requester(self):
        self.env.update(SENTINEL_ACCESS_REVIEW_TRIGGER='monthly', SENTINEL_ACCESS_REVIEW_REQUESTER='')
        process = start_ad_service_process(self.command, cwd=self.root, env=self.env, store=self.vault, process_factory=Mock(return_value=Mock()))
        context = json.loads(process.context_path.read_text())
        self.assertEqual(context['env']['SENTINEL_ACCESS_REVIEW_TRIGGER'], 'monthly')
        self.assertEqual(context['env']['SENTINEL_ACCESS_REVIEW_REQUESTER'], '')

    def test_server_selection_survives_service_account_context_without_other_environment_secrets(self):
        for selection, expected in (([' SRV01 ', 'srv01', 'srv02.example.invalid'], ['srv01', 'srv02.example.invalid']), ([], [])):
            self.env['SENTINEL_ACCESS_REVIEW_SERVERS'] = json.dumps(selection)
            process = start_ad_service_process(self.command, cwd=self.root, env=self.env, store=self.vault,
                                               process_factory=Mock(return_value=Mock()))
            payload = json.loads(process.context_path.read_text(encoding='utf-8'))
            self.assertEqual(json.loads(payload['env']['SENTINEL_ACCESS_REVIEW_SERVERS']), expected)
            self.assertNotIn('SENHA_OUTRO_MODULO', payload['env'])

    def test_invalid_selection_never_launches_the_service_collector(self):
        factory = Mock()
        for invalid in ('null', '"srv01"', '["srv01;whoami"]', '["127.0.0.1"]', 'BROKEN'):
            self.env['SENTINEL_ACCESS_REVIEW_SERVERS'] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ServiceAccountError):
                start_ad_service_process(self.command, cwd=self.root, env=self.env, store=self.vault, process_factory=factory)
        factory.assert_not_called()

    def test_native_launch_uses_target_profile_and_protected_start(self):
        kernel, advapi = Mock(), Mock()
        secret_buffers = []
        def create(user, domain, secret, logon_flags, application, line, flags, environment, cwd, startup, info):
            self.assertEqual((user, domain), ('svc.ad', 'TESTE'))
            self.assertEqual(secret.value, self.password)
            secret_buffers.append(secret)
            self.assertEqual(logon_flags, 1)
            self.assertEqual(flags, 0x14)
            self.assertIsNone(environment)
            info._obj.process, info._obj.thread, info._obj.pid = 100, 101, 42
            return True
        advapi.CreateProcessWithLogonW.side_effect = create
        kernel.WaitForSingleObject.return_value = 0x102
        kernel.ResumeThread.return_value = 1
        with patch('services.access_review_v1.service_account.os.name', 'nt'), \
             patch('services.access_review_v1.service_account.ctypes.WinDLL', create=True,
                   side_effect=lambda name, **kw:kernel if name == 'kernel32' else advapi):
            process = WindowsLogonProcess(['powershell.exe','-File','bootstrap.ps1'], self.username, self.password, str(self.root))
            self.assertEqual(secret_buffers[0].value, '')
            self.assertIsNone(process.poll())
            with self.assertRaises(subprocess.TimeoutExpired):
                process.wait(timeout=0)
            process.resume()
            process.kill()
            process.close()
        kernel.ResumeThread.assert_called_once_with(101)
        kernel.TerminateProcess.assert_called_once_with(100, 1)


if __name__ == '__main__':
    unittest.main()
