import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT/'scripts/database/activate_regional_access.ps1'
PS = shutil.which('powershell.exe')


@unittest.skipUnless(PS, 'Windows PowerShell required')
class RegionalAccessActivationScriptTest(unittest.TestCase):
    def run_ps(self, *args):
        return subprocess.run([PS, '-NoProfile', '-NonInteractive', *args],
            env=dict(os.environ, COMPUTERNAME='NOT_RIGEL'), capture_output=True, timeout=25)

    def test_parser_plan_and_machine_guard(self):
        path = str(SCRIPT).replace("'", "''")
        result = self.run_ps('-Command', "$e=$null;$t=$null;"
            "[System.Management.Automation.Language.Parser]::ParseFile('"+path+
            "',[ref]$t,[ref]$e)|Out-Null;if($e.Count){exit 1}")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_ps('-File', str(SCRIPT), '-SomentePlano')
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_ps('-File', str(SCRIPT))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'Execute somente no Rigel', result.stderr)

    def workflow(self, *, resume=False, empty=False, fail=None):
        source = SCRIPT.read_text(encoding='utf-8')
        body = source[source.index("$stage = 'preflight'"):].replace('.AddSeconds(120)', '.AddSeconds(1)')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root/'regional-access-cutover-20261222_080000_123'; folder.mkdir()
            (folder/'backup-confirmado.json').write_text(json.dumps({
                'backup_confirmado':True,'arquivo':'sentinel-20261222T110000123456Z.dump'}))
            trace = root/'trace.json'
            setup = '\n'.join('$'+name+"='"+str(value).replace("'", "''")+"'" for name,value in {
                'root':root,'backupRoot':root,'BackupDirectory':folder,'required':root/'required.json',
                'config':root/'config.json','trace':trace,'ReviewedSource':root/'reviewed.json'}.items())
            setup += '\n$Retomar=$'+str(resume).lower()+'\n$script:initialized=$'+str(not empty and resume).lower()
            setup += "\n$failure='"+str(fail)+"'\n"
            setup += r'''
$ExpectedDigest='aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
$python='Fake-Python';$helper='synthetic';$backupHelper='backup'
$service='Fake-Service';$psql='Fake-Psql';$ddl='synthetic'
$identity=[pscustomobject]@{User=[pscustomobject]@{Value='S-1-5-18'}}
$script:calls=[Collections.Generic.List[string]]::new()
function Assert-File { param($Path) }
function Assert-CutoverFolder { param($Path) return $Path }
function Assert-Backup { param($DumpName) $script:calls.Add('backup-check') }
function Read-Host { param($Prompt) if($Retomar){return 'RETOMAR SQL'}else{return 'ATIVAR SQL'} }
function Set-Acl { param($LiteralPath,$AclObject) }
function Disable-ScheduledTask { param($TaskName,$ErrorAction) $script:calls.Add('disable') }
function Enable-ScheduledTask { param($TaskName,$ErrorAction) $script:calls.Add('enable') }
function Fake-Service { param($Action,$ProjectDir,$Port) $script:calls.Add('web:'+ $Action) }
function Fake-Psql { $script:calls.Add('ddl');$global:LASTEXITCODE=0 }
function Fake-Python {
    $script:calls.Add('backup');$global:LASTEXITCODE=0
    return '{"backup_confirmado":true,"arquivo":"sentinel-20261222T110000123456Z.dump"}'
}
function Invoke-WebRequest {
    param($Uri,[switch]$UseBasicParsing,$TimeoutSec)
    if($failure -eq 'health'){throw 'Synthetic HTTP failure'}
    return [pscustomobject]@{StatusCode=200}
}
function Invoke-Helper {
    param($Arguments)
    $mode=$Arguments[0];$script:calls.Add($mode)
    if($failure -eq $mode){throw 'Synthetic failure'}
    switch($mode){
        '--review' { return [pscustomobject]@{} }
        '--check-database' {
            if($Arguments -contains '--source' -and -not $script:initialized){throw 'No committed load'}
            return [pscustomobject]@{schema_sql='ausente';revisao=1;conteudo_integral_confere_com_origem=$true;relatorio_sql_validado=$true}
        }
        '--capture' { return [pscustomobject]@{conteudo_integral_confere_com_copia_revisada=$true} }
        '--apply' { $script:initialized=$true; return [pscustomobject]@{commit_executado=$true} }
        '--select' {
            if(-not $script:initialized){throw 'Selection before load'}
            Set-Content -LiteralPath $required -Value '{"version":1}'
            Set-Content -LiteralPath $config -Value '{"backend":"postgresql"}'
            return [pscustomobject]@{backend_permissoes_regionais='postgresql_exclusivo'}
        }
    }
}
'''
            script = root/'workflow.ps1'
            script.write_text(setup+'\ntry {\n'+body+'\n} catch {} finally {\n'
                "@{calls=@($script:calls);flags=((Test-Path -LiteralPath $required) -and (Test-Path -LiteralPath $config))}|ConvertTo-Json -Depth 6|Set-Content -LiteralPath $trace\n}", encoding='utf-8-sig')
            result = self.run_ps('-File', str(script))
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            self.assertTrue(trace.exists(), result.stderr)
            return json.loads(trace.read_text(encoding='utf-8-sig'))

    def test_fresh_workflow_orders_backup_stop_capture_load_select_start(self):
        result = self.workflow()
        calls = result['calls']
        for first,second in (('backup','web:stop'),('web:stop','--capture'),('--capture','ddl'),
                             ('ddl','--apply'),('--apply','--select'),('--select','web:start')):
            self.assertLess(calls.index(first), calls.index(second))
        self.assertTrue(result['flags'])
        self.assertEqual(calls[-1], '--check-database')

    def test_resume_checks_existing_load_and_never_inserts_again(self):
        result = self.workflow(resume=True)
        self.assertNotIn('--apply', result['calls'])
        self.assertNotIn('ddl', result['calls'])
        self.assertNotIn('backup', result['calls'])
        self.assertTrue(result['flags'])

    def test_empty_resume_does_not_load_select_or_restart(self):
        result = self.workflow(resume=True, empty=True)
        for action in ('--apply','--select','web:start'):
            self.assertNotIn(action, result['calls'])
        self.assertFalse(result['flags'])

    def test_failure_before_load_can_restart_legacy(self):
        result = self.workflow(fail='--capture')
        self.assertIn('web:start', result['calls'])
        self.assertNotIn('--apply', result['calls'])
        self.assertFalse(result['flags'])

    def test_uncertain_load_never_restarts_or_selects_legacy(self):
        result = self.workflow(fail='--apply')
        self.assertNotIn('web:start', result['calls'])
        self.assertNotIn('--select', result['calls'])
        self.assertFalse(result['flags'])

    def test_selection_failure_preserves_load_without_starting_legacy(self):
        result = self.workflow(fail='--select')
        self.assertIn('--apply', result['calls'])
        self.assertNotIn('web:start', result['calls'])

    def test_health_failure_preserves_selected_sql_flags(self):
        result = self.workflow(fail='health')
        self.assertTrue(result['flags'])
        self.assertEqual(result['calls'].count('web:start'), 1)


if __name__ == '__main__':
    unittest.main()
