import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/database/activate_access_review_history.ps1'


@unittest.skipUnless(shutil.which('powershell.exe'), 'Windows PowerShell required')
class AccessReviewHistoryActivationTest(unittest.TestCase):
    def run_flow(self, *, resume=False, initialized=False, fail_load=False, fail_verify=False,
                 fail_backup=False, fail_stop=False, busy=False, partial=False, selected=False, bad_hash=False,
                 no_tasks=False, cancel=False, bad_flag=False):
        source = SCRIPT.read_text(encoding='utf-8')
        functions = source[source.index('function Invoke-JsonPython {'):source.index("$stage = 'preflight'")]
        body = source[source.index("$stage = 'preflight'"):]
        body = body.replace("Write-Output ('Ativacao interrompida na etapa: '+$stage)",
            "Write-Output ('TEST FAILURE: '+$_.Exception.Message)\n    Write-Output ('Ativacao interrompida na etapa: '+$stage)")
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            root = Path(directory)
            (root / 'automatico').mkdir()
            (root / 'instance/access_review').mkdir(parents=True)
            for name in ('python.exe', 'migration.py', 'backup.py'):
                (root / name).write_text('test placeholder')
            folder = root / 'access-review-cutover-20261218_120000_123'
            if resume:
                folder.mkdir()
                (folder / 'queue.sqlite3').write_bytes(b'frozen queue')
                (folder / 'executions.sqlite3').write_bytes(b'frozen executions')
                (folder / 'contexto.json').write_text(json.dumps({'version': 1,
                    'source': str(root / 'instance/access_review'), 'account_sid': 'S-1-5-18',
                    'web_enabled': True, 'tasks': [] if no_tasks else [{'name': 'ReviewMonthly', 'path': '\\', 'enabled': True}],
                    'digest': 'a'*64, 'queue_sha256': '0'*64 if bad_hash else hashlib.sha256(b'frozen queue').hexdigest(),
                    'executions_sha256': hashlib.sha256(b'frozen executions').hexdigest(),
                    'backup_file': 'sentinel-20261218T120000123456Z.dump', 'load_attempted': True}))
            required, config = root / 'instance/required.json', root / 'instance/config.json'
            if partial or selected: required.write_text('{"version":2}' if bad_flag else '{"version":1}')
            if selected: config.write_text('{"backend":"postgresql"}')
            values = {'root': root, 'backupRoot': root, 'automatic': root / 'automatico', 'python': root / 'python.exe',
                'migration': root / 'migration.py', 'backupScript': root / 'backup.py',
                'sourceRoot': root / 'instance/access_review', 'required': required, 'config': config, 'BackupDirectory': folder}
            setup = "Set-StrictMode -Version Latest\n$ErrorActionPreference='Stop'\n" + '\n'.join(
                '$'+name+"='"+str(value).replace("'", "''")+"'" for name, value in values.items())
            for name, value in dict(Retomar=resume, initialized=initialized, failLoad=fail_load,
                    failVerify=fail_verify, failBackup=fail_backup, failStop=fail_stop, busy=busy,
                    noTasks=no_tasks, cancel=cancel).items():
                setup += '\n$'+name+'=$'+str(value).lower()
            setup += r'''
$identity=[pscustomobject]@{User=[Security.Principal.SecurityIdentifier]::new('S-1-5-18')}
$service='Invoke-FakeService'
$script:calls=[Collections.Generic.List[string]]::new()
$script:schema=$initialized
$script:initialized=$initialized
$script:webEnabled=-not $Retomar
$script:reviewEnabled=-not $Retomar
'''
            mocks = r'''
function Assert-PrivateFolder { param([string]$Path) return $Path }
function Assert-File {
 param([string]$Path)
 if ($Path -eq 'Invoke-FakeService') { return }
 if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw 'test dependency missing' }
}
function Set-Acl { param($LiteralPath,$AclObject) }
function Read-Host { param($Prompt) if ($cancel) {return 'CANCELAR'}; return 'ATIVAR SQL' }
function Wait-Http { $script:calls.Add('http') }
function Get-Date { param($Format) return '20261218_120000_123' }
function Get-ScheduledTask {
 param($TaskName,$TaskPath,$ErrorAction)
 return [pscustomobject]@{TaskName=$TaskName;TaskPath='\';
  Principal=[pscustomobject]@{UserId='S-1-5-18'};
  Settings=[pscustomobject]@{Enabled=$(if ($TaskName -eq 'AutomacaoWebStartup') {$script:webEnabled} else {$script:reviewEnabled})}}
}
function Review-Tasks { if (-not $noTasks) { Get-ScheduledTask -TaskName 'ReviewMonthly' } }
function Review-Processes { if ($busy) { return @('active-process') }; return @() }
function Disable-ScheduledTask {
 param($TaskName,$TaskPath,$ErrorAction)
 $script:calls.Add('disable:'+ $TaskName)
 if ($TaskName -eq 'AutomacaoWebStartup') {$script:webEnabled=$false} else {$script:reviewEnabled=$false}
}
function Enable-ScheduledTask {
 param($TaskName,$TaskPath,$ErrorAction)
 $script:calls.Add('enable:'+ $TaskName)
 if ($TaskName -eq 'AutomacaoWebStartup') {$script:webEnabled=$true} else {$script:reviewEnabled=$true}
}
function Invoke-FakeService {
 param($Action,$ProjectDir,$Port)
 $script:calls.Add('web:'+ $Action)
 $global:LASTEXITCODE=0
 if ($Action -eq 'stop' -and $failStop) { throw 'stop not confirmed' }
}
function Invoke-JsonPython {
 param($Script,[string[]]$Arguments)
 $script:calls.Add('backup')
 if ($failBackup) { throw 'backup failed' }
 return [pscustomobject]@{backup_confirmado=$true;arquivo='sentinel-20261218T120000123456Z.dump'}
}
function Invoke-Migration {
 param([string[]]$Arguments)
 $mode=if ($null -ne $Arguments -and $Arguments.Count) {$Arguments[0]} else {'simulate'}
 $script:calls.Add($mode)
 switch ($mode) {
  '--check-database' {
   if ($Arguments -contains '--verify-source') { $script:calls.Add('verify-integral') }
   return [pscustomobject]@{autoridade_inicializada=$script:initialized;
    destino_vazio=($script:schema -and -not $script:initialized);schema_sql=$(if($script:schema){'presente'}else{'ausente'});
    digest_carga=('a'*64);conteudo_integral_confere_com_copia_congelada=(-not $failVerify)}
  }
  '--freeze-to' {
   [IO.File]::WriteAllBytes((Join-Path $Arguments[1] 'queue.sqlite3'),[Text.Encoding]::ASCII.GetBytes('frozen queue'))
   [IO.File]::WriteAllBytes((Join-Path $Arguments[1] 'executions.sqlite3'),[Text.Encoding]::ASCII.GetBytes('frozen executions'))
  }
  '--prepare-schema' { $script:schema=$true }
  '--apply' {
   $script:initialized=$true
   if ($failLoad) { throw 'commit may exist' }
   return [pscustomobject]@{commit_executado=$true}
  }
 }
 return [pscustomobject]@{digest_carga=('a'*64);backup_confirmado=$true}
}
'''
            wrapper = setup+'\n'+functions+'\n'+mocks+'\ntry { & {\n'+body+'\n} } catch {}\n'
            wrapper += r'''
[pscustomobject]@{calls=@($script:calls.ToArray());web_enabled=$script:webEnabled;
 review_enabled=$script:reviewEnabled;initialized=$script:initialized;
 required=(Test-Path -LiteralPath $required);config=(Test-Path -LiteralPath $config)} | ConvertTo-Json -Compress
'''
            runner = root / 'test-flow.ps1'
            runner.write_text(wrapper, encoding='utf-8-sig')
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-File', str(runner)],
                capture_output=True, timeout=25, text=True, encoding='utf-8', errors='replace')
            if result.returncode: self.fail(result.stderr[-1600:])
            report = json.loads(result.stdout.strip().splitlines()[-1])
            report['transcript'] = result.stdout
            return report

    def test_new_cutover_backs_up_stops_freezes_and_compares_before_selection(self):
        result = self.run_flow()
        calls = result['calls']
        self.assertEqual(calls.count('--apply'), 1, result)
        self.assertLess(calls.index('backup'), calls.index('web:stop'))
        self.assertLess(calls.index('disable:ReviewMonthly'), calls.index('--freeze-to'))
        self.assertLess(calls.index('web:stop'), calls.index('--freeze-to'))
        self.assertLess(calls.index('--apply'), calls.index('verify-integral'))
        self.assertLess(calls.index('verify-integral'), calls.index('--probe-primary'))
        self.assertTrue(result['required'] and result['config'], result)
        self.assertTrue(result['web_enabled'] and result['review_enabled'], result)

    def test_resume_existing_commit_never_reloads_and_completes_partial_selection(self):
        result = self.run_flow(resume=True, initialized=True, partial=True)
        self.assertNotIn('--apply', result['calls'])
        self.assertNotIn('--prepare-schema', result['calls'])
        self.assertNotIn('--freeze-to', result['calls'])
        self.assertIn('verify-integral', result['calls'])
        self.assertTrue(result['config'] and result['web_enabled'], result)

    def test_uncertain_commit_never_selects_or_restarts_old_writers(self):
        result = self.run_flow(fail_load=True)
        self.assertTrue(result['initialized'], result)
        self.assertFalse(result['web_enabled'] or result['review_enabled'])
        self.assertFalse(result['required'] or result['config'])
        self.assertNotIn('web:start', result['calls'])

    def test_integral_mismatch_preserves_pause_and_does_not_select(self):
        result = self.run_flow(fail_verify=True)
        self.assertTrue(result['initialized'], result)
        self.assertFalse(result['web_enabled'] or result['review_enabled'])
        self.assertFalse(result['required'] or result['config'])

    def test_backup_failure_never_stops_services(self):
        result = self.run_flow(fail_backup=True)
        self.assertFalse(any(call.startswith('disable:') for call in result['calls']), result)
        self.assertNotIn('--apply', result['calls'])

    def test_stop_failure_before_load_restores_original_tasks(self):
        result = self.run_flow(fail_stop=True)
        self.assertTrue(result['web_enabled'] and result['review_enabled'], result)
        self.assertNotIn('--apply', result['calls'])

    def test_existing_active_executor_is_not_killed_or_paused(self):
        result = self.run_flow(busy=True)
        self.assertFalse(any(call.startswith('disable:') for call in result['calls']), result)
        self.assertNotIn('web:stop', result['calls'])

    def test_resume_selected_sql_does_not_pause_or_replay(self):
        result = self.run_flow(resume=True, initialized=True, selected=True)
        self.assertNotIn('--apply', result['calls'])
        self.assertNotIn('--freeze-to', result['calls'])
        self.assertNotIn('web:stop', result['calls'])
        self.assertIn('--probe-primary', result['calls'])
        self.assertTrue(result['web_enabled'], result)

    def test_bad_frozen_hash_stops_resume_before_flags_or_data(self):
        result = self.run_flow(resume=True, initialized=True, partial=True, bad_hash=True)
        self.assertNotIn('--apply', result['calls'])
        self.assertNotIn('--probe-primary', result['calls'])
        self.assertFalse(result['config'])

    def test_no_local_tasks_cloud_only_still_migrates_and_restarts_web(self):
        result = self.run_flow(no_tasks=True)
        self.assertTrue(result['config'] and result['web_enabled'], result)
        self.assertEqual(result['calls'].count('--apply'), 1, result)

    def test_cancel_before_backup_does_not_pause_or_write(self):
        result = self.run_flow(cancel=True)
        self.assertNotIn('backup', result['calls'])
        self.assertNotIn('web:stop', result['calls'])
        self.assertNotIn('--apply', result['calls'])

    def test_resume_empty_destination_can_load_only_after_sql_check_without_recopy(self):
        result = self.run_flow(resume=True, initialized=False)
        self.assertEqual(result['calls'].count('--apply'), 1, result)
        self.assertLess(result['calls'].index('--check-database'), result['calls'].index('--apply'))
        self.assertNotIn('--freeze-to', result['calls'])
        self.assertTrue(result['config'], result)

    def test_bad_existing_flag_is_preserved_and_never_overwritten(self):
        result = self.run_flow(resume=True, initialized=True, partial=True, bad_flag=True)
        self.assertFalse(result['config'])
        self.assertFalse(result['web_enabled'])
        self.assertNotIn('--apply', result['calls'])


if __name__ == '__main__':
    unittest.main()
