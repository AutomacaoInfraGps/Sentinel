import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from services.access_review_v1.rigel_test import TestMouseActivity, verify_package

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('rigel_package_builder', ROOT / 'tools/manual/build_rigel_test_package.py')
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class RigelPackageTest(unittest.TestCase):
    def test_package_is_complete_isolated_and_contains_no_runtime_or_credentials(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder, archive = builder.build(temporary, label='synthetic-rigel')
            manifest = verify_package(folder)
            self.assertIn('core/secret_store.py', manifest['files'])
            self.assertIn('services/access_review_v1/service_account.py', manifest['files'])
            self.assertIn('services/access_review_history_storage.py', manifest['files'])
            self.assertIn('services/access_review_history_repository.py', manifest['files'])
            self.assertIn('services/access_review_v1/automation/ad_v2/assets/acl-right-names.json', manifest['files'])
            # Carrega os scripts reais do ZIP sem consultar AD nem abrir interface.
            load_script = folder / 'Check-Load.ps1'
            load_script.write_text("$ErrorActionPreference='Stop'\n. (Join-Path $PSScriptRoot 'services/access_review_v1/automation/ad_v2/Coletar-PilotoAD.ps1')\nif($script:KnownAclNames.Count -lt 1){throw 'CATALOGO_VAZIO'}\nWrite-Output 'COLETOR_CARREGADO'\n", encoding='utf-8-sig')
            loaded = subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-File',str(load_script)],
                                    cwd=temporary, capture_output=True, text=True, errors='replace', timeout=30)
            self.assertEqual(loaded.returncode, 0, loaded.stdout + loaded.stderr)
            self.assertIn('COLETOR_CARREGADO', loaded.stdout)
            for name in manifest['files']:
                if name.endswith('.ps1'):
                    self.assertTrue((folder / name).read_bytes().startswith(b'\xef\xbb\xbf'))
            self.assertEqual((folder / 'services/access_review_v1/rigel_test.py').read_bytes(),
                             (ROOT / 'services/access_review_v1/rigel_test.py').read_bytes())
            with ZipFile(archive) as package:
                self.assertIsNone(package.testzip())
                for name in package.namelist():
                    self.assertTrue(name.startswith('synthetic-rigel/'))
                    self.assertFalse(any(part in name.split('/') for part in ('.credentials','.git','instance','output','venv','.venv','__pycache__')))
            code = ('import sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); '
                    'from services.access_review_v1 import runner, service_account; '
                    'import core.secret_store as vault; '
                    'assert Path(runner.__file__).is_relative_to(sys.argv[1]); '
                    'assert Path(vault.__file__).is_relative_to(sys.argv[1]); '
                    'assert vault.DEFAULT_STORE_PATH.is_relative_to(sys.argv[1]); '
                    'from services.access_review_v1.rigel_test import main; '
                    'import importlib.util; original_find_spec=importlib.util.find_spec; '
                    'importlib.util.find_spec=lambda name: None if name=="lxml" else original_find_spec(name); '
                    'raise SystemExit(main(["verificar"]))')
            result = subprocess.run([sys.executable, '-I', '-c', code, str(folder)],
                                    cwd=temporary, capture_output=True, text=True, errors='replace', timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse((folder / '.credentials').exists())
            self.assertFalse((folder / 'instance').exists())
            (folder / 'Testar-Rigel.py').write_text('tampered', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'HASH_DO_PACOTE_DIVERGENTE'):
                verify_package(folder)

    def test_mouse_activity_starts_once_and_stops_when_test_finishes(self):
        probe = Mock()
        probe.available.return_value = True
        probe.idle_seconds.return_value = 20
        probe.move.side_effect = lambda: moved.set()
        import threading
        moved = threading.Event()
        activity = TestMouseActivity(True, probe_factory=lambda:probe)
        try:
            activity.start()
            original = activity.thread
            activity.start()
            self.assertIs(activity.thread, original)
            self.assertTrue(moved.wait(3))
        finally:
            activity.close()
        self.assertFalse(activity.thread.is_alive())
        self.assertTrue(activity.samples[0]['moved'])
        activity.start()
        self.assertFalse(activity.thread.is_alive())

    def test_disabled_mouse_does_not_construct_a_probe_or_modify_desktop(self):
        factory = Mock()
        activity = TestMouseActivity(False, probe_factory=factory)
        activity.start()
        activity.close()
        factory.assert_not_called()

    def test_collection_failure_stops_mouse_and_writes_a_coded_report(self):
        from services.access_review_v1 import runner, rigel_test
        from services.access_review_v1.service_account import ServiceAccountError
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            activity = Mock(samples=[], thread=None)
            def failure(*args, **kwargs):
                kwargs['progress'](15, 'Preparando capturas')
                raise ServiceAccountError('SECRET_NEVER_DISPLAY', 'SERVICE_LOGON')
            with patch('services.access_review_v1.service_account.service_credentials'), \
                 patch.object(rigel_test, 'prepare', return_value=root / 'instance/access_review'), \
                 patch.object(rigel_test, 'TestMouseActivity', return_value=activity), \
                 patch.object(runner, 'run_access_review', side_effect=failure):
                self.assertEqual(rigel_test.collect(root, True), 1)
            activity.start.assert_called_once()
            activity.close.assert_called_once()
            report = next((root / 'resultados-teste').glob('*/Resultado-Teste.json'))
            self.assertEqual(json.loads(report.read_text(encoding='utf-8'))['code'], 'SERVICE_LOGON')
            self.assertNotIn('SECRET_NEVER_DISPLAY', report.read_text(encoding='utf-8'))
            self.assertNotIn('SECRET_NEVER_DISPLAY', report.with_name('Log-Tecnico.log').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
