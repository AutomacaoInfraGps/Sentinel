"""Parse and execute only the plan/host guard, never production operations."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/database/rehearse_regional_access.ps1'
POWERSHELL = shutil.which('powershell.exe')


@unittest.skipUnless(POWERSHELL, 'Windows PowerShell required')
class RegionalAccessRehearsalScriptTest(unittest.TestCase):
    def run_ps(self, *args, cwd=None):
        return subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', *args], cwd=cwd,
            env=dict(os.environ, COMPUTERNAME='NOT_RIGEL'), capture_output=True, timeout=20)

    def test_parser(self):
        path = str(SCRIPT).replace("'", "''")
        result = self.run_ps('-Command', "$e=$null;$t=$null;"
            "[System.Management.Automation.Language.Parser]::ParseFile('" + path +
            "',[ref]$t,[ref]$e)|Out-Null;if($e.Count){exit 1}")
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))

    def test_plan_and_host_guard_have_no_side_effects(self):
        with tempfile.TemporaryDirectory(prefix='.regional-access-plan-', dir=ROOT) as directory:
            result = self.run_ps('-File', str(SCRIPT), '-SomentePlano', cwd=directory)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            self.assertIn(b'Sem parar web', result.stdout)
            self.assertEqual(list(Path(directory).iterdir()), [])
            result = self.run_ps('-File', str(SCRIPT), cwd=directory)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b'Execute somente no Rigel', result.stderr)
            self.assertEqual(list(Path(directory).iterdir()), [])


class RegionalAccessRehearsalContractTest(unittest.TestCase):
    def test_restricted_restore_precedes_rollback_without_production_activation(self):
        script = SCRIPT.read_text(encoding='utf-8')
        for forbidden in ('--apply', 'Remove-Item', 'DROP DATABASE', '-Action stop', 'ALTER ROLE',
                          'Disable-ScheduledTask', 'Stop-Process', '--no-owner', '--no-privileges',
                          'unifi_observation', '049_'):
            self.assertNotIn(forbidden, script)
        self.assertIn('--rehearse-db $database --expected-digest $ExpectedDigest', script)
        self.assertIn("$simulation.modo -ne 'copia_congelada_permissoes_regionais'", script)
        self.assertIn('$identity.User.Value -ne $taskSid.Value', script)
        self.assertIn('$acl.SetAccessRuleProtection($true, $false)', script)
        self.assertLess(script.index('Set-Acl -LiteralPath $folder'), script.index('$migration --freeze-to $frozen'))
        self.assertLess(script.index('$simulation.digest_carga -cne $ExpectedDigest'),
                        script.index("Invoke-Pg 'createdb.exe'"))
        self.assertLess(script.index('REVOKE ALL ON DATABASE'), script.index("Invoke-Pg 'pg_restore.exe'"))
        self.assertIn("'--exit-on-error', '--single-transaction', $dump", script)
        self.assertIn("OR to_regclass('operacional.regional_access_runtime') IS NOT NULL", script)
        self.assertIn("'sentinel_admin', '-d', $database, '-W', '-v', 'ON_ERROR_STOP=1', '-f', $ddl", script)
        self.assertIn('--freeze-to $frozen --expected-digest $ExpectedDigest', script)
        self.assertIn('if (-not $ExpectedDigest -or', script)


if __name__ == '__main__':
    unittest.main()
