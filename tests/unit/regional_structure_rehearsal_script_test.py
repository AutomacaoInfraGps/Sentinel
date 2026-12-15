"""PowerShell orchestration checks; no PostgreSQL, vault or production execution."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/database/rehearse_regional_structure.ps1'
POWERSHELL = shutil.which('powershell.exe')


@unittest.skipUnless(POWERSHELL, 'Windows PowerShell required')
class RegionalStructureRehearsalScriptTest(unittest.TestCase):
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

    def test_plan_needs_no_rigel_dependencies_and_creates_no_files(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_powershell('-File', str(SCRIPT), '-SomentePlano', cwd=directory)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            self.assertIn(b'rollback obrigatorio', result.stdout)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_execution_outside_rigel_fails_before_preparation(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_powershell('-File', str(SCRIPT), cwd=directory)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b'Execute somente no Rigel', result.stderr)
            self.assertEqual(list(Path(directory).iterdir()), [])


class RegionalStructureRehearsalSafetyContractTest(unittest.TestCase):
    def setUp(self):
        self.script = SCRIPT.read_text(encoding='utf-8')

    def test_rehearsal_does_not_activate_or_delete_anything(self):
        for forbidden in ('--apply', 'Remove-Item', 'DROP DATABASE', '-Action stop',
                          'ALTER ROLE', 'regional-structure-storage.json'):
            self.assertNotIn(forbidden, self.script)
        self.assertIn('--rehearse-db $database', self.script)
        self.assertIn('--expected-digest $simulation.digest_carga', self.script)
        self.assertIn("$database = 'sentinel_regional_rehearsal_' + $stamp", self.script)

    def test_restricted_backup_and_database_precede_sensitive_copy_and_restore(self):
        self.assertLess(self.script.index('Set-Acl -LiteralPath $folder'),
                        self.script.index("Invoke-Pg 'pg_dump.exe'"))
        self.assertLess(self.script.index('Copy-Item -LiteralPath $source'),
                        self.script.index("Invoke-Pg 'pg_restore.exe'"))
        self.assertLess(self.script.index('REVOKE ALL ON DATABASE'),
                        self.script.index("Invoke-Pg 'pg_restore.exe'"))
        self.assertIn('GRANT CONNECT ON DATABASE', self.script)
        self.assertIn('$identity.User.Value -ne $taskSid.Value', self.script)

    def test_restore_preserves_acl_and_verifies_rollback_after_load(self):
        calls = '\n'.join(line for line in self.script.splitlines()
                          if not line.lstrip().startswith('#'))
        for forbidden in ('--no-owner', '--no-privileges', '--create'):
            self.assertNotIn(forbidden, calls)
        self.assertIn("'--exit-on-error', '--single-transaction', $dump", calls)
        self.assertIn('OR EXISTS (SELECT 1 FROM operacional.estrutura_regional_runtime)', calls)
        self.assertLess(calls.index('--rehearse-db $database'), calls.index('$rollbackSql ='))


if __name__ == '__main__':
    unittest.main()
