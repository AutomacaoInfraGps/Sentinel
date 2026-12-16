"""PowerShell parser/plan checks only, never PostgreSQL or production execution."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/database/rehearse_server_observation.ps1'
POWERSHELL = shutil.which('powershell.exe')


@unittest.skipUnless(POWERSHELL, 'Windows PowerShell required')
class ServerObservationRehearsalScriptTest(unittest.TestCase):
    def run_ps(self, *args, cwd=None):
        return subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', *args], cwd=cwd,
                              env=dict(os.environ, COMPUTERNAME='SYNTHETIC_NOT_RIGEL'),
                              capture_output=True, timeout=20)

    def test_parser(self):
        path = str(SCRIPT).replace("'", "''")
        result = self.run_ps('-Command', "$e=$null;$t=$null;"
            "[System.Management.Automation.Language.Parser]::ParseFile('" + path +
            "',[ref]$t,[ref]$e)|Out-Null;if($e.Count){exit 1}")
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))

    def test_plan_has_no_side_effects_or_production_dependencies(self):
        with tempfile.TemporaryDirectory(prefix='.server-plan-', dir=ROOT) as directory:
            result = self.run_ps('-File', str(SCRIPT), '-SomentePlano', cwd=directory)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            self.assertIn(b'Sem parar web', result.stdout)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_non_rigel_rejected_before_dependencies(self):
        with tempfile.TemporaryDirectory(prefix='.server-plan-', dir=ROOT) as directory:
            result = self.run_ps('-File', str(SCRIPT), '-ExpectedDigest', 'a' * 64, cwd=directory)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b'Execute somente no Rigel', result.stderr)
            self.assertEqual(list(Path(directory).iterdir()), [])


class ServerObservationRehearsalContractTest(unittest.TestCase):
    def test_no_production_activation_or_global_role_changes(self):
        script = SCRIPT.read_text(encoding='utf-8')
        for forbidden in ('--apply', 'Remove-Item', 'DROP DATABASE', '-Action stop', 'ALTER ROLE',
                          'Disable-ScheduledTask', 'Stop-Process', 'server-observation-storage.json',
                          '--no-owner', '--no-privileges'):
            self.assertNotIn(forbidden, script)
        self.assertIn('--rehearse-db $database --expected-digest $ExpectedDigest', script)
        self.assertIn("$simulation.modo -ne 'copia_congelada_observacoes_servidores'", script)
        self.assertIn("'sentinel_admin', '-d', $database, '-W', '-v', 'ON_ERROR_STOP=1', '-f', $ddl", script)
        self.assertIn("'--exit-on-error', '--single-transaction', $dump", script)
        self.assertLessEqual(len('sentinel_server_observation_rehearsal_20261215_100000_001'), 63)

    def test_acl_identity_and_digest_precede_restore(self):
        script = SCRIPT.read_text(encoding='utf-8')
        self.assertIn('$identity.User.Value -ne $taskSid.Value', script)
        self.assertIn('$acl.SetAccessRuleProtection($true, $false)', script)
        self.assertLess(script.index('Set-Acl -LiteralPath $folder'), script.index('$migration --freeze-to $frozen'))
        self.assertLess(script.index('$simulation.digest_carga -cne $ExpectedDigest'),
                        script.index("Invoke-Pg 'createdb.exe'"))
        self.assertLess(script.index('REVOKE ALL ON DATABASE'), script.index("Invoke-Pg 'pg_restore.exe'"))
        self.assertIn("OR to_regclass('operacional.server_observation_runtime') IS NOT NULL", script)
        self.assertLess(script.index("Invoke-Pg 'pg_dump.exe'"),
                        script.index('$migration --freeze-to $frozen'))


if __name__ == '__main__':
    unittest.main()
