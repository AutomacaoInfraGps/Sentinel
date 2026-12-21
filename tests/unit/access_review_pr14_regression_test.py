"""Integration regressions from PR14 against the SQL-enabled main."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import shutil
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from core.secret_store import JsonSecretStore
from services.access_review_v1 import ad_vault


class SyntheticProtector:
    name = 'synthetic-pr14-only'

    def protect(self, value):
        return value.encode()[::-1]

    def unprotect(self, value):
        return value[::-1].decode()


class Pr14RegressionTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.legacy = JsonSecretStore(self.root / 'shared.json', protector=SyntheticProtector())
        self.scoped = JsonSecretStore(self.root / 'scoped/secrets.json', protector=SyntheticProtector())

    def test_first_web_registration_preserves_other_legacy_systems_without_copying_backend_secrets(self):
        previous = {'access-review/zabbix/username': 'old-user', 'access-review/zabbix/password': 'old-pass',
                    'access-review/grafana/username': 'other-user', 'access-review/grafana/password': 'other-pass',
                    'access-review/automate/signed-url': 'SYNTHETIC_BACKEND_SECRET',
                    'sentinel/postgresql/collector/password': 'SYNTHETIC_SQL_SECRET'}
        self.legacy.put_many(previous)
        new = {'access-review/zabbix/username': 'new-user', 'access-review/zabbix/password': 'new-pass'}
        ad_vault.save_review_credentials(new, store=self.scoped, legacy=self.legacy)
        self.assertEqual(self.scoped.get_many(new), new)
        self.assertEqual(self.scoped.get('access-review/grafana/password'), 'other-pass')
        self.assertFalse(self.scoped.contains('access-review/automate/signed-url'))
        self.assertFalse(self.scoped.contains('sentinel/postgresql/collector/password'))
        self.assertEqual(self.legacy.get_many(previous), previous)

    def test_failed_legacy_read_does_not_activate_an_incomplete_scoped_vault(self):
        legacy = Mock()
        legacy.path.exists.return_value = True
        legacy.contains.return_value = True
        legacy.get_many.side_effect = PermissionError('Synthetic no access')
        with self.assertRaises(PermissionError):
            ad_vault.save_review_credentials({'access-review/zabbix/password': 'new'}, store=self.scoped, legacy=legacy)
        self.assertFalse(self.scoped.path.exists())

    def test_explicit_new_identity_registration_needs_no_shared_backend_vault_access(self):
        legacy = Mock()
        value = {'access-review/zabbix/username': 'new-user', 'access-review/zabbix/password': 'new-pass'}
        ad_vault.save_review_credentials(value, store=self.scoped, legacy=legacy, import_legacy=False)
        legacy.get_many.assert_not_called()
        legacy.contains.assert_not_called()
        self.assertEqual(self.scoped.get_many(value), value)

    def test_concurrent_first_registrations_do_not_restore_stale_legacy_values(self):
        self.legacy.put_many({'access-review/zabbix/password': 'old-zabbix', 'access-review/grafana/password': 'old-grafana'})
        def save(system):
            ad_vault.save_review_credentials({f'access-review/{system}/password': 'new-'+system},
                                             store=self.scoped, legacy=self.legacy)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(save, ('zabbix', 'grafana')))
        self.assertEqual(self.scoped.get_many(['access-review/zabbix/password', 'access-review/grafana/password']),
                         {'access-review/zabbix/password': 'new-zabbix', 'access-review/grafana/password': 'new-grafana'})

    def test_atomic_event_append_keeps_sql_executor_claim_and_other_metadata(self):
        from tests.unit import access_review_history_session_test as sql_fixture
        from services.access_review_history_session import sql_job_store
        fixture = sql_fixture.AccessReviewHistorySessionTest(methodName='runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        store = sql_job_store(fixture.root, connection_factory=fixture.factory, identity_validator=lambda cursor: None)
        value = {'id': 'pr14-sql-event', 'created_at': 1.0, 'status': 'running', 'percent': 45,
                 'meta': {'_automate': {'state': 'executing'}, 'windows_servers': ['srv01'], 'events': []}}
        store.save(value)
        store.append_event(value['id'], 'queue', 'running', 'Synthetic dispatch activity')
        saved = store.get(value['id'])
        self.assertEqual(saved['percent'], 45)
        self.assertEqual(saved['meta']['_automate']['state'], 'executing')
        self.assertEqual(saved['meta']['windows_servers'], ['srv01'])
        self.assertEqual(saved['meta']['event_count'], 1)
        self.assertFalse((fixture.root / 'queue.sqlite3').exists())

    @unittest.skipUnless(shutil.which('powershell.exe'), 'Windows PowerShell required')
    def test_service_powershell_forwards_selection_and_keeps_it_optional(self):
        project = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory(dir=project) as folder:
            root = Path(folder).resolve()
            code = root / 'code'
            code.mkdir()
            source = project / 'services/access_review_v1/automation/Executar-AD-Servico.ps1'
            (code / 'Executar-AD-Servico.ps1').write_text(source.read_text(encoding='utf-8'), encoding='utf-8-sig')
            (code / 'execute.ps1').write_text("param($Area,$SaidaAD)\nif($env:SENTINEL_ACCESS_REVIEW_SERVERS){Write-Output $env:SENTINEL_ACCESS_REVIEW_SERVERS}else{Write-Output 'MISSING'}\nexit 0\n", encoding='utf-8-sig')
            for selection in (None, [], ['srv01.example.invalid']):
                context = {'SENTINEL_ACCESS_REVIEW_HOME': str(root), 'SENTINEL_ACCESS_REVIEW_CODE': str(code),
                    'SENTINEL_ACCESS_REVIEW_PYTHON': sys.executable,
                    'SENTINEL_ACCESS_REVIEW_PROGRESS_FILE': str(root / 'runtime/progress.json'),
                    'SENTINEL_ACCESS_REVIEW_TRIGGER': 'manual', 'SENTINEL_ACCESS_REVIEW_REQUESTER': 'synthetic-requester'}
                if selection is not None:
                    context['SENTINEL_ACCESS_REVIEW_SERVERS'] = json.dumps(selection)
                data = root / 'env.json'
                data.write_text(json.dumps(context), encoding='utf-8')
                driver = root / 'launch.ps1'
                driver.write_text(r'''
$ErrorActionPreference='Stop'
$env:SENTINEL_ACCESS_REVIEW_SERVERS=$null
$identity=[Security.Principal.WindowsIdentity]::GetCurrent().Name
$sha=[Security.Cryptography.SHA256]::Create()
try{$hash=[BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($identity.ToLowerInvariant()))).Replace('-','').ToLowerInvariant()}finally{$sha.Dispose()}
$context=[ordered]@{env=(Get-Content -LiteralPath (Join-Path $PSScriptRoot 'env.json') -Raw | ConvertFrom-Json);identity_hash=$hash}
$path=Join-Path $PSScriptRoot 'context.json'
$context | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $path -Encoding UTF8
& (Join-Path $PSScriptRoot 'code/Executar-AD-Servico.ps1') -Contexto $path
''', encoding='utf-8-sig')
                result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-File', str(driver)],
                    capture_output=True, text=True, errors='replace', timeout=20)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(result.stdout.strip(), 'MISSING' if selection is None else json.dumps(selection))


if __name__ == '__main__':
    unittest.main()
