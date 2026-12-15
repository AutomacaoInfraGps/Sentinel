import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from core.secret_store import JsonSecretStore, SecretStoreError
from services.access_review_v1 import ad_vault, configure_credentials, service_account


class SyntheticProtector:
    name = 'synthetic-test-only'

    def protect(self, value):
        return value.encode('utf-8')[::-1]

    def unprotect(self, value):
        return value[::-1].decode('utf-8')


class AdVaultTest(unittest.TestCase):
    def test_same_references_do_not_overwrite_other_windows_identity(self):
        with tempfile.TemporaryDirectory() as folder:
            common = Path(folder) / 'sentinel-secrets.json'
            factory = lambda path: JsonSecretStore(path, protector=SyntheticProtector())
            with patch.object(ad_vault, 'DEFAULT_STORE_PATH', common), \
                 patch.object(ad_vault, 'JsonSecretStore', side_effect=factory):
                stores = []
                for sid, password in [('S-1-5-21-100-101', 'SYNTHETIC_OWNER'),
                                      ('S-1-5-21-100-102', 'SYNTHETIC_WORKER')]:
                    with patch.object(ad_vault, 'current_windows_sid', return_value=sid):
                        store = ad_vault.ad_secret_store()
                    store.put_many(dict(zip(service_account.REFERENCES, ('TEST\\svc', password))))
                    stores.append(store)
                self.assertNotEqual(stores[0].path.parent, stores[1].path.parent)
                self.assertEqual(service_account.service_credentials(stores[0])[1], 'SYNTHETIC_OWNER')
                self.assertEqual(service_account.service_credentials(stores[1])[1], 'SYNTHETIC_WORKER')
                self.assertFalse(common.exists())

    def test_invalid_identity_cannot_select_path(self):
        for sid in ('../other', '', 'S-1-5/other', None):
            with self.subTest(sid=sid), patch.object(ad_vault, 'current_windows_sid', return_value=sid), \
                 self.assertRaises(SecretStoreError):
                ad_vault.ad_secret_store()

    def test_configuration_and_reader_use_the_identity_store(self):
        vault = Mock()
        vault.get_many.return_value = dict(zip(service_account.REFERENCES, ('TEST\\svc', 'SYNTHETIC')))
        with patch.object(service_account, 'ad_secret_store', return_value=vault):
            self.assertEqual(service_account.service_credentials(), ('TEST\\svc', 'SYNTHETIC'))
        with patch.object(sys, 'argv', ['configure_credentials', 'ad']), \
             patch.object(configure_credentials, 'getpass', side_effect=['TEST\\svc', 'SYNTHETIC']), \
             patch.object(configure_credentials, 'ad_secret_store', return_value=vault), \
             patch.object(configure_credentials, 'JsonSecretStore') as common:
            configure_credentials.main()
        common.assert_not_called()
        vault.put_many.assert_called_once_with(dict(zip(service_account.REFERENCES, ('TEST\\svc', 'SYNTHETIC'))))

    @unittest.skipUnless(os.name == 'nt', 'Windows token API')
    def test_native_sid_comes_from_current_process_token(self):
        sid = ad_vault.current_windows_sid()
        self.assertRegex(sid, r'^S-1-\d+(?:-\d+)+$')
        self.assertEqual(sid, ad_vault.current_windows_sid())


@unittest.skipUnless(os.name == 'nt', 'Windows PowerShell launcher')
class PadLauncherTest(unittest.TestCase):
    def test_routes_manual_and_monthly_and_propagates_exit_code(self):
        source = Path(__file__).resolve().parents[2] / 'services/access_review_v1/automation/Executar-PAD.ps1'
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module = root / 'services/access_review_v1'
            script = module / 'automation/Executar-PAD.ps1'
            script.parent.mkdir(parents=True)
            shutil.copyfile(source, script)
            (root / 'services/__init__.py').touch()
            (module / '__init__.py').touch()
            for name in ('run_automate', 'run_monthly'):
                (module / (name + '.py')).write_text(
                    'import json, os, sys\nprint(json.dumps([__file__, os.getcwd(), sys.argv[1:]]))\nraise SystemExit(2)\n',
                    encoding='utf-8')
            identifier = '11111111-1111-4111-8111-111111111111'
            for origin in ('Manual', 'Mensal'):
                command = ['powershell.exe', '-NoLogo', '-NoProfile', '-File', str(script),
                           '-Python', sys.executable, '-ExecutionId', identifier, '-Origem', origin]
                result = subprocess.run(command, cwd=root.parent, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 2, result.stderr)
                filename, cwd, arguments = json.loads(result.stdout.strip())
                self.assertEqual(Path(filename).stem, 'run_monthly' if origin == 'Mensal' else 'run_automate')
                self.assertTrue(Path(cwd).samefile(root))
                self.assertIn(identifier, arguments)
                self.assertEqual('--inside-pad' in arguments, origin == 'Mensal')
            result = subprocess.run(command[:command.index('-ExecutionId')] + ['-ExecutionId', 'INVALID'],
                                    capture_output=True, text=True, timeout=30)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(identifier, result.stdout)
