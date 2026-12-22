import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

ROOT=Path(__file__).resolve().parents[2]
SCRIPT=ROOT/'scripts/database/rehearse_access_review_configuration.ps1'
POWERSHELL=shutil.which('powershell.exe')


@unittest.skipUnless(POWERSHELL,'Windows PowerShell required')
class ConfigurationRehearsalScriptTest(unittest.TestCase):
    def run_ps(self,*args,cwd=None):
        return subprocess.run([POWERSHELL,'-NoProfile','-NonInteractive',*args],cwd=cwd,
                              env=dict(os.environ,COMPUTERNAME='NOT_RIGEL'),capture_output=True,timeout=20)

    def test_parser_and_plan_and_host_guard_without_production_operations(self):
        path=str(SCRIPT).replace("'","''")
        parsed=self.run_ps('-Command',"$e=$null;$t=$null;[System.Management.Automation.Language.Parser]::ParseFile('"+
                           path+"',[ref]$t,[ref]$e)|Out-Null;if($e.Count){exit 1}")
        self.assertEqual(parsed.returncode,0,parsed.stderr.decode(errors='replace'))
        with TemporaryDirectory(prefix='.configuration-rehearsal-plan-',dir=ROOT) as folder:
            plan=self.run_ps('-File',str(SCRIPT),'-SomentePlano',cwd=folder)
            self.assertEqual(plan.returncode,0,plan.stderr.decode(errors='replace'))
            self.assertIn(b'Sem parar web',plan.stdout)
            blocked=self.run_ps('-File',str(SCRIPT),cwd=folder)
            self.assertNotEqual(blocked.returncode,0)
            self.assertIn(b'Execute somente no Rigel',blocked.stderr)
            self.assertEqual(list(Path(folder).iterdir()),[])


class ConfigurationRehearsalContractTest(unittest.TestCase):
    def test_restore_is_restricted_ddl_is_isolated_and_no_activation_is_available(self):
        script=SCRIPT.read_text(encoding='utf-8')
        for forbidden in ('--apply','Remove-Item','DROP DATABASE','-Action stop','ALTER ROLE',
                          'Disable-ScheduledTask','Stop-Process','--no-owner','--no-privileges'):
            self.assertNotIn(forbidden,script)
        self.assertIn('$identity.User.Value -ne $taskSid.Value',script)
        self.assertIn('$acl.SetAccessRuleProtection($true, $false)',script)
        self.assertIn("OR to_regclass('operacional.access_review_configuration_runtime') IS NOT NULL",script)
        self.assertLess(script.index('Set-Acl -LiteralPath $folder'),script.index('$migration --freeze-to $frozen'))
        self.assertLess(script.index('$simulation.digest_carga -cne $ExpectedDigest'),script.index("Invoke-Pg 'createdb.exe'"))
        self.assertLess(script.index('REVOKE ALL ON DATABASE'),script.index("Invoke-Pg 'pg_restore.exe'"))
        self.assertIn("'--exit-on-error', '--single-transaction', $dump",script)
        self.assertIn("'sentinel_admin', '-d', $database, '-W', '-v', 'ON_ERROR_STOP=1', '-f', $ddl",script)
        self.assertIn('--rehearse-db $database --expected-digest $ExpectedDigest',script)
        self.assertIn('054_access_review_configuration_repository.sql',script)
        self.assertNotIn('053_',script)


if __name__=='__main__':
    unittest.main()
