import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from services.access_review_v1.settings import MODELS


ROOT = Path(__file__).resolve().parents[2]


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


prepare_script = module('prepare_pad_test', ROOT / 'services/access_review_v1/automation/test_rigel/Homologar-PA.py')
builder = module('build_pad_test', ROOT / 'tools/manual/build_rigel_test_package.py')


class MemoryStore:
    def __init__(self, path, values=None):
        self.path = path
        self.values = values or {}
        self.requested = []

    def get_many(self, refs):
        self.requested = refs
        return {ref: self.values[ref] for ref in refs}

    def put_many(self, values):
        self.values.update(values)


class PadPackageTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / 'test'
        self.production = Path(self.temporary.name) / 'production'
        home = self.production / 'instance/access_review'
        for name in ('config', 'credentials', 'modelos'):
            (home / name).mkdir(parents=True)
        for area in prepare_script.AREAS:
            config = json.loads((ROOT / 'services/access_review_v1/config' / (area + '.example.json')).read_text())
            for key in config:
                if key.endswith('_url'):
                    config[key] = 'https://example.invalid'
                if key.endswith('_adom'):
                    config[key] = 'synthetic'
            (home / 'config' / (area + '.json')).write_text(json.dumps(config))
            (home / 'modelos' / MODELS[area]).write_bytes(b'synthetic-model')
        self.refs = {key: 'test/' + key for key in prepare_script.KEYS}
        (home / 'credentials/credentials.json').write_text(
            json.dumps({key: {'credential_ref': ref} for key, ref in self.refs.items()}))
        (self.production / 'instance/access-review-storage.json').write_text('{"backend":"postgresql"}')
        self.source = MemoryStore(self.production / '.credentials/secrets.json',
                                  {ref: 'PRIVATE-' + key for key, ref in self.refs.items()})
        self.source.values['sentinel/postgresql/collector/password'] = 'NOT_FOR_TESTS'
        self.target = MemoryStore(self.root / '.credentials/access-review-web/synthetic/secrets.json')

    def prepare(self):
        return prepare_script.prepare(self.root, self.production, source_store=self.source, target_store=self.target)

    def test_prepare_reads_only_web_accesses_and_preserves_production(self):
        before = {str(p): p.read_bytes() for p in self.production.rglob('*') if p.is_file()}
        home = self.prepare()
        after = {str(p): p.read_bytes() for p in self.production.rglob('*') if p.is_file()}
        self.assertEqual(before, after)
        self.assertEqual(set(self.source.requested), set(self.refs.values()))
        self.assertNotIn('NOT_FOR_TESTS', str(self.target.values))
        self.assertFalse((self.root / 'instance/access-review-storage.json').exists())
        self.assertEqual(json.loads((home / 'config/sharepoint.json').read_text()), {'enabled': False})
        self.assertEqual(json.loads((home / 'config/auditorias.json').read_text())['areas'], ['linux', 'firewalls'])
        for path in self.root.rglob('*'):
            if path.is_file():
                self.assertNotIn(b'PRIVATE-', path.read_bytes())

    def test_invalid_security_configuration_is_not_changed_or_copied(self):
        path = self.production / 'instance/access_review/config/linux.json'
        config = json.loads(path.read_text())
        config['verify_tls'] = False
        path.write_text(json.dumps(config))
        with self.assertRaisesRegex(ValueError, 'HOMOLOGATION_HTTPS'):
            self.prepare()
        self.assertFalse(self.target.values)
        self.assertFalse(self.root.exists())

    def test_preparation_rejects_overlapping_roots(self):
        with self.assertRaisesRegex(ValueError, 'HOMOLOGATION_PATH'):
            prepare_script.prepare(self.production, self.production,
                                   source_store=self.source, target_store=self.target)

    def test_sql_configuration_authority_blocks_legacy_copy_before_vault_access(self):
        flag=self.production/'instance/access-review-configuration-sql-only.json'
        flag.write_text('{"version":1}')
        with self.assertRaisesRegex(ValueError,'HOMOLOGATION_CONFIG_SQL'):
            self.prepare()
        self.assertEqual(self.source.requested,[])
        self.assertFalse(self.target.values)
        self.assertFalse(self.root.exists())

    def test_configuration_selectors_are_rejected_in_isolated_package(self):
        self.prepare()
        marker=self.root/'instance/access-review-configuration-storage.json'
        marker.write_text('{"backend":"postgresql"}')
        with self.assertRaisesRegex(ValueError,'HOMOLOGATION_SQL'):
            prepare_script.check_location(self.root,expected=self.root)

    def test_selection_of_production_sql_is_rejected_before_execution(self):
        home = self.prepare()
        prepare_script.check_location(self.root, expected=self.root)
        marker = self.root / 'instance/access-review-sql-only.json'
        marker.write_text('{"version":1}')
        with self.assertRaisesRegex(ValueError, 'HOMOLOGATION_SQL'):
            prepare_script.check_location(self.root, expected=self.root)
        self.assertTrue(home.exists())

    def test_package_imports_real_executor_and_all_web_collectors_in_isolation(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder, archive = builder.build(temporary, label='synthetic-pad')
            code = '''
import importlib, os, sys
from pathlib import Path
root=Path(sys.argv[1]).resolve()
sys.path.insert(0,str(root))
from services.access_review_v1 import runner, run_automate, run_monthly, collector_diagnostics
from services.access_review_v1.rigel_test import verify_package
verify_package(root)
from services.access_review_history_storage import enabled
assert not enabled(root/'instance/access_review')
for mod in (runner,run_automate,run_monthly,collector_diagnostics):
    assert Path(mod.__file__).resolve().is_relative_to(root)
os.environ['SENTINEL_ACCESS_REVIEW_HOME']=str(root/'instance/access_review')
sys.path.insert(0,str(root/'services/access_review_v1/automation/src'))
for name in ('auditoria_linux_web','auditoria_firewalls_web','auditoria_admanager_web',
             'render_auditoria_linux','render_auditoria_firewalls','render_auditoria_admanager'):
    mod=importlib.import_module(name)
    assert Path(mod.__file__).resolve().is_relative_to(root)
print('PACKAGE_IMPORT_OK')
'''
            result = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(folder)],
                                    cwd=temporary, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('PACKAGE_IMPORT_OK', result.stdout)
            self.assertFalse((folder / '.credentials').exists())
            self.assertFalse((folder / 'instance').exists())
            with ZipFile(archive) as package:
                self.assertIsNone(package.testzip())
                for name in package.namelist():
                    self.assertFalse(set(Path(name).parts) & {'.credentials', 'instance', 'environment.json', '.git'})
                self.assertIn('synthetic-pad/Executar-Homologacao.ps1', package.namelist())


if __name__ == '__main__':
    unittest.main()
