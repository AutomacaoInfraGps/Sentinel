"""PowerShell preparation checks; never execute PostgreSQL or production steps."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/database/rehearse_switch_metadata.ps1'
POWERSHELL = shutil.which('powershell.exe')


@unittest.skipUnless(POWERSHELL, 'Windows PowerShell required')
class SwitchMetadataRehearsalScriptTest(unittest.TestCase):
    def run_powershell(self, *args, cwd=None):
        environment = dict(os.environ, COMPUTERNAME='SYNTHETIC_NOT_RIGEL')
        return subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', *args],
                              cwd=cwd, env=environment, capture_output=True, timeout=20)

    def test_script_parses_in_windows_powershell(self):
        path = str(SCRIPT).replace("'", "''")
        command = ("$e=$null; $t=$null; "
                   "[System.Management.Automation.Language.Parser]::ParseFile('" + path +
                   "',[ref]$t,[ref]$e) | Out-Null; if ($e.Count) { exit 1 }")
        result = self.run_powershell('-Command', command)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))

    def test_plan_creates_no_files_and_needs_no_digest_or_rigel_dependencies(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_powershell('-File', str(SCRIPT), '-SomentePlano', cwd=directory)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            self.assertIn(b'rollback obrigatorio', result.stdout)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_execution_outside_rigel_fails_before_preparation(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_powershell('-File', str(SCRIPT), '-ExpectedDigest', 'a' * 64, cwd=directory)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b'Execute somente no Rigel', result.stderr)
            self.assertEqual(list(Path(directory).iterdir()), [])


class SwitchMetadataRehearsalSafetyContractTest(unittest.TestCase):
    def setUp(self):
        self.script = SCRIPT.read_text(encoding='utf-8')
        self.calls = '\n'.join(line for line in self.script.splitlines()
                               if not line.lstrip().startswith('#'))

    def test_does_not_activate_stop_web_delete_or_modify_global_roles(self):
        for forbidden in ('--apply', 'Remove-Item', 'DROP DATABASE', '-Action stop', 'ALTER ROLE',
                          'switch-metadata-storage.json', 'switch-metadata-sql-only.json',
                          'Disable-ScheduledTask', 'Stop-Process'):
            self.assertNotIn(forbidden, self.calls)
        self.assertIn('--rehearse-db $database', self.calls)
        self.assertIn("$database = 'sentinel_switch_metadata_rehearsal_' + $stamp", self.calls)
        self.assertIn("$database -cnotmatch '^sentinel_switch_metadata_rehearsal_", self.calls)
        self.assertLessEqual(len('sentinel_switch_metadata_rehearsal_20261214_120000_123'), 63)

    def test_exact_reviewed_digest_is_checked_before_backup_and_isolated_database_creation(self):
        self.assertIn("$ExpectedDigest -cnotmatch '^[0-9a-f]{64}$'", self.calls)
        comparison = self.calls.index('$simulation.digest_carga -cne $ExpectedDigest')
        self.assertLess(comparison, self.calls.index("Invoke-Pg 'pg_dump.exe'"))
        self.assertLess(comparison, self.calls.index("Invoke-Pg 'createdb.exe'"))
        self.assertIn('--expected-digest $ExpectedDigest', self.calls)

    def test_acl_precedes_copy_and_dump_and_database_restriction_precedes_restore(self):
        acl = self.calls.index('Set-Acl -LiteralPath $folder')
        self.assertLess(acl, self.calls.index('Copy-Item -LiteralPath $source'))
        self.assertLess(acl, self.calls.index("Invoke-Pg 'pg_dump.exe'"))
        self.assertLess(self.calls.index('REVOKE ALL ON DATABASE'),
                        self.calls.index("Invoke-Pg 'pg_restore.exe'"))
        self.assertIn('GRANT CONNECT ON DATABASE', self.calls)
        self.assertIn('$acl.SetAccessRuleProtection($true, $false)', self.calls)
        self.assertIn('$identity.User.Value -ne $taskSid.Value', self.calls)

    def test_restore_keeps_permissions_ddl_targets_only_isolated_database_and_rollback_is_rechecked(self):
        for forbidden in ('--no-owner', '--no-privileges', '--create'):
            self.assertNotIn(forbidden, self.calls)
        self.assertIn("'--exit-on-error', '--single-transaction', $dump", self.calls)
        self.assertIn("'sentinel_admin', '-d', $database, '-W', '-v', 'ON_ERROR_STOP=1', '-f', $ddl", self.calls)
        self.assertIn('OR EXISTS (SELECT 1 FROM operacional.switch_metadata_runtime)', self.calls)
        self.assertIn("OR to_regclass('operacional.switch_metadata_runtime') IS NOT NULL", self.calls)
        self.assertLess(self.calls.index('--rehearse-db $database'), self.calls.index('$rollbackSql ='))


if __name__ == '__main__':
    unittest.main()
