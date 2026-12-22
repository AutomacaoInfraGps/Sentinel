"""Cutover script guards and syntax only; never execute production activation."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/database/activate_regional_structure.ps1'
POWERSHELL = shutil.which('powershell.exe')


@unittest.skipUnless(POWERSHELL, 'Windows PowerShell required')
class RegionalActivationPowerShellTest(unittest.TestCase):
    def run_script(self, *arguments, cwd=None):
        return subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', *arguments],
            env=dict(os.environ, COMPUTERNAME='SYNTHETIC_NOT_RIGEL'),
            cwd=cwd or ROOT, capture_output=True, timeout=20)

    def test_production_script_parses_without_execution(self):
        path = str(SCRIPT).replace("'", "''")
        command = ("$e=$null; $t=$null; "
                   "[System.Management.Automation.Language.Parser]::ParseFile('" + path +
                   "',[ref]$t,[ref]$e) | Out-Null; if ($e.Count) { exit 1 }")
        result = self.run_script('-Command', command)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))

    def test_plan_is_read_only_and_needs_no_production_dependencies(self):
        with tempfile.TemporaryDirectory(prefix='regional-activation-test-', dir=ROOT) as directory:
            result = self.run_script('-File', str(SCRIPT), '-SomentePlano', cwd=directory)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            self.assertIn(b'Nunca voltar automaticamente ao JSON', result.stdout)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_wrong_machine_is_rejected_before_admin_tasks_vault_or_sql(self):
        result = self.run_script('-File', str(SCRIPT))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'Execute somente no Rigel', result.stderr)
        self.assertNotIn(b'Senha:', result.stdout + result.stderr)


class RegionalActivationSafetyContractTest(unittest.TestCase):
    def setUp(self):
        self.script = SCRIPT.read_text(encoding='utf-8')

    def test_confirmation_identity_and_existing_flags_precede_writes(self):
        for guard in ('WindowsBuiltInRole]::Administrator', '$identity.User.Value -ne $taskSid.Value',
                      '$task.Settings.Enabled', '-cne $confirmation', 'Test-Path -LiteralPath $config',
                      "to_regclass('operacional.estrutura_regional_runtime') IS NOT NULL"):
            self.assertIn(guard, self.script)
        self.assertLess(self.script.index('-cne $confirmation'), self.script.index('New-Item -ItemType'))

    def test_backup_is_restricted_before_writes_and_ddl_precedes_downtime(self):
        self.assertLess(self.script.index('Set-Acl -LiteralPath $folder'),
                        self.script.index("Invoke-Pg 'pg_dump.exe'"))
        self.assertLess(self.script.index("$stage = 'ddl_039'"),
                        self.script.index("$stage = 'parada_web'"))
        self.assertIn('--list $dump', self.script)
        self.assertIn('Get-FileHash -LiteralPath $frozen', self.script)

    def test_task_stays_disabled_until_load_checked_and_flags_selected(self):
        self.assertLess(self.script.index('Disable-ScheduledTask'),
                        self.script.index('$loadAttempted = $true'))
        self.assertLess(self.script.index('$loadAttempted = $true'),
                        self.script.index("Invoke-Migration @('--apply'"))
        self.assertLess(self.script.index("Invoke-Migration @('--check-database', '--verify-source')"),
                        self.script.index('Write-NewFlag $required'))
        self.assertLess(self.script.index('$sqlSelected = $true'),
                        self.script.index("$stage = 'reinicio_sql'"))
        self.assertIn('if ($taskDisabled -and -not $loadAttempted)', self.script)
        self.assertIn('elseif ($loadAttempted -and -not $sqlSelected)', self.script)
        self.assertIn('[IO.FileMode]::CreateNew', self.script)
        self.assertNotIn('Remove-Item', self.script)
        self.assertNotIn('DROP ', self.script)

    def test_source_retired_only_after_sql_and_private_backup_paths_verified(self):
        self.assertLess(self.script.index('$sqlSelected = $true'),
                        self.script.index('Move-Item -LiteralPath $source'))
        self.assertLess(self.script.index('$resolvedFolder.StartsWith($backupRoot'),
                        self.script.index('Move-Item -LiteralPath $source'))
        self.assertIn('Get-FileHash -LiteralPath $retired', self.script)
        self.assertIn("'C:\\Automacao'", self.script)
        self.assertIn("'regional-structure-storage.json'", self.script)
        self.assertIn("'regional-structure-sql-only.json'", self.script)
        self.assertNotIn('Restore-Item', self.script)

    def test_resume_is_explicit_and_cannot_repeat_initialization_or_ddl(self):
        self.assertIn("{ 'RETOMAR SQL' }", self.script)
        self.assertIn('$expectedTaskEnabled = -not $RetomarCargaConfirmada', self.script)
        self.assertIn('$loadAttempted = [bool]$RetomarCargaConfirmada', self.script)
        self.assertIn("$item.Name -cnotmatch '^regional-cutover-", self.script)
        self.assertIn('$item.Parent.FullName -ne $backupRoot', self.script)
        self.assertIn('require_stopped_web()', self.script)
        resume = self.script.split('if ($RetomarCargaConfirmada) {\n        $stage', 1)[1].split('} else {', 1)[0]
        self.assertNotIn('Invoke-Pg', resume)
        self.assertNotIn('--apply', resume)
        self.assertNotIn('Copy-Item', resume)
        load_block = self.script.split('if (-not $RetomarCargaConfirmada) {', 1)[1].split("$stage = 'conferencia_sql'", 1)[0]
        self.assertIn("Invoke-Migration @('--apply'", load_block)
        self.assertIn('conteudo_integral_confere_com_origem', self.script)


if __name__ == '__main__':
    unittest.main()
