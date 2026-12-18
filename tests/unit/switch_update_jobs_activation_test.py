import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/database/activate_switch_update_jobs.ps1'


@unittest.skipUnless(shutil.which('powershell.exe'), 'Windows PowerShell required')
class SwitchJobsActivationTest(unittest.TestCase):
    def run_flow(self, *, resume=False, initialized=False, fail_load=False, fail_verify=False,
                 fail_backup=False, fail_stop=False, busy=False, revision=1, partial=False, bad_flag=False,
                 batch=False):
        source = SCRIPT.read_text(encoding='utf-8')
        functions = source[source.index('function Invoke-JsonPython {'):source.index("$stage = 'preflight_tarefas'")]
        body = source[source.index("$stage = 'preflight_tarefas'"):]
        body = body.replace("Write-Output ('Ativacao interrompida na etapa: ' + $stage)",
            "Write-Output ('TEST FAILURE: ' + $_.Exception.Message)\n    Write-Output ('Ativacao interrompida na etapa: ' + $stage)")
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            root = Path(directory)
            (root / 'automatico').mkdir()
            (root / 'instance').mkdir()
            (root / 'data/switch_updates').mkdir(parents=True)
            (root / 'python.exe').write_bytes(b'not executable')
            (root / 'source.sqlite3').write_bytes(b'original source')
            (root / 'environment.json').write_text('{}')
            if batch:
                shutil.copyfile(ROOT / 'executar_switch_update_worker.bat', root / 'executar_switch_update_worker.bat')
                for environment in ('.venv31410', '.venv'):
                    executable = root / environment / 'Scripts/python.exe'
                    executable.parent.mkdir(parents=True)
                    executable.write_bytes(b'not executable')
            folder = root / 'switch-jobs-cutover-20261218_120000_123'
            if resume:
                folder.mkdir()
                (folder / 'historico.sqlite3').write_bytes(b'frozen source')
                (folder / 'contexto.json').write_text(json.dumps({'version': 1,
                    'source': str(root / 'source.sqlite3'), 'worker': 'SentinelSwitchUpdateWorker',
                    'account_sid': 'S-1-5-18', 'digest': 'a'*64,
                    'frozen_sha256': hashlib.sha256(b'frozen source').hexdigest(),
                    'backup_file': 'sentinel-20261218T120000123456Z.dump', 'load_attempted': True}))
            required, config = root / 'instance/required.json', root / 'instance/config.json'
            if partial or revision > 1 or bad_flag:
                required.write_text('{"version":2}' if bad_flag else '{"version":1}')
            if revision > 1:
                config.write_text('{"backend":"postgresql"}')
            values = {'root': root, 'backupRoot': root, 'automatic': root / 'automatico',
                'python': root / 'python.exe', 'migration': root / 'migration.py',
                'backupScript': root / 'backup.py', 'source': root / 'source.sqlite3',
                'workerLock': root / 'data/switch_updates/switch_update_worker.lock',
                'required': required, 'config': config, 'BackupDirectory': folder}
            setup = "Set-StrictMode -Version Latest\n$ErrorActionPreference='Stop'\n" + '\n'.join('$' + name + "='" + str(value).replace("'", "''") + "'"
                              for name, value in values.items())
            for name, value in dict(Retomar=resume, initialized=initialized, failLoad=fail_load,
                    failVerify=fail_verify, failBackup=fail_backup, failStop=fail_stop, busy=busy, useBatch=batch).items():
                setup += '\n$' + name + '=$' + str(value).lower()
            setup += '\n$revision=' + str(revision)
            setup += r'''
$identity=[pscustomobject]@{User=[Security.Principal.SecurityIdentifier]::new('S-1-5-18')}
$service='Invoke-FakeService'
$script:calls=[Collections.Generic.List[string]]::new()
$script:schema=$initialized
$script:initialized=$initialized
$script:webEnabled=-not $Retomar
$script:workerEnabled=-not $Retomar
$script:taskStarted=$false
$script:clock=0
'''
            mocks = r'''
function Assert-PrivateFolder { param([string]$Path) return $Path }
function Set-Acl { param($LiteralPath,$AclObject) }
function Read-Host { param($Prompt) return 'ATIVAR SQL' }
function Start-Sleep {
 param($Seconds,$Milliseconds)
 if ($Milliseconds) { Microsoft.PowerShell.Utility\Start-Sleep -Milliseconds $Milliseconds }
}
function Get-Date {
 param($Format)
 if ($Format) { return '20261218_120000_123' }
 $stamp=([datetime]'2026-12-18T12:00:00').AddSeconds($script:clock)
 if ($busy) { $script:clock+=120 }
 return $stamp
}
function Get-ScheduledTask {
 param($TaskName,$ErrorAction)
 $enabled=if ($TaskName -eq 'AutomacaoWebStartup') {$script:webEnabled} else {$script:workerEnabled}
 return [pscustomobject]@{Principal=[pscustomobject]@{UserId='S-1-5-18'};
  Settings=[pscustomobject]@{Enabled=$enabled}; State=$(if ($busy) {'Running'} else {'Ready'});
  Actions=@([pscustomobject]@{Execute=$(if ($useBatch) {'cmd.exe'} else {Join-Path $root 'python.exe'});
   Arguments=$(if ($useBatch) {'/c "'+ (Join-Path $root 'executar_switch_update_worker.bat') +'"'} else {'-m services.switch_update_v01.worker'});
   WorkingDirectory=$(if ($useBatch) {''} else {$root})})}
}
function Disable-ScheduledTask {
 param($TaskName,$ErrorAction)
 $script:calls.Add('disable:'+ $TaskName)
 if ($TaskName -eq 'AutomacaoWebStartup') {$script:webEnabled=$false} else {$script:workerEnabled=$false}
}
function Enable-ScheduledTask {
 param($TaskName,$ErrorAction)
 $script:calls.Add('enable:'+ $TaskName)
 if ($TaskName -eq 'AutomacaoWebStartup') {$script:webEnabled=$true} else {$script:workerEnabled=$true}
}
function Start-ScheduledTask { param($TaskName,$ErrorAction) $script:calls.Add('start-worker'); $script:taskStarted=$true }
function Get-ScheduledTaskInfo {
 param($TaskName,$ErrorAction)
 return [pscustomobject]@{LastRunTime=$(if ($script:taskStarted) {[datetime]'2099-01-01'} else {[datetime]'2000-01-01'}); LastTaskResult=0}
}
function Worker-Processes { return @() }
function Wait-Http { $script:calls.Add('http') }
function Invoke-FakeService {
 param($Action,$ProjectDir,$Port)
 $script:calls.Add('web:'+ $Action)
 $global:LASTEXITCODE=0
 if ($Action -eq 'stop' -and $failStop) {throw 'stop not confirmed'}
}
function Invoke-JsonPython {
 param($Script,[string[]]$Arguments,$Interpreter=$python)
 if ($Script -eq $migration) {
  $script:calls.Add('worker-python:'+ $Interpreter)
  return [pscustomobject]@{autoridade_inicializada=$script:initialized}
 }
 $script:calls.Add('backup')
 if ($failBackup) {throw 'backup failed'}
 return [pscustomobject]@{backup_confirmado=$true;arquivo='sentinel-20261218T120000123456Z.dump'}
}
function Invoke-Migration {
 param([string[]]$Arguments)
 $mode=if ($null -ne $Arguments -and $Arguments.Count) {$Arguments[0]} else {'simulate'}
 $script:calls.Add($mode)
 switch ($mode) {
  '--check-database' {
   return [pscustomobject]@{autoridade_inicializada=$script:initialized;destino_vazio=($script:schema -and -not $script:initialized);
    revisao=$revision; digest_carga=('a'*64);conteudo_integral_e_referencias_conferem=(-not $failVerify);relatorio_sql_validado=$true}
  }
  '--freeze-to' {[IO.File]::WriteAllBytes($Arguments[1],[Text.Encoding]::ASCII.GetBytes('frozen source'))}
  '--prepare-schema' {$script:schema=$true}
  '--apply' {
   $script:initialized=$true
   if ($failLoad) {throw 'commit may exist'}
   return [pscustomobject]@{commit_executado=$true;modo='carga_sql_confirmada'}
  }
 }
 return [pscustomobject]@{digest_carga=('a'*64);backup_confirmado=$true;backend='postgresql_exclusivo'}
}
'''
            wrapper = setup + '\n' + functions + '\n' + mocks + '\ntry { & {\n' + body + '\n} } catch {}\n'
            wrapper += r'''
[pscustomobject]@{calls=@($script:calls.ToArray());web_enabled=$script:webEnabled;
 worker_enabled=$script:workerEnabled;initialized=$script:initialized;
 required=(Test-Path -LiteralPath $required);config=(Test-Path -LiteralPath $config)} | ConvertTo-Json -Compress
'''
            runner = root / 'test-flow.ps1'
            runner.write_text(wrapper, encoding='utf-8-sig')
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-File', str(runner)],
                                    capture_output=True, timeout=25, text=True, encoding='utf-8', errors='replace')
            if result.returncode:
                self.fail(result.stderr[-1600:])
            report = json.loads(result.stdout.strip().splitlines()[-1])
            report['transcript'] = result.stdout
            return report

    def test_new_load_stops_writers_before_freeze_and_verifies_before_selection(self):
        result = self.run_flow()
        calls = result['calls']
        self.assertEqual(calls.count('--apply'), 1, result)
        self.assertLess(calls.index('backup'), calls.index('web:stop'))
        self.assertLess(calls.index('disable:SentinelSwitchUpdateWorker'), calls.index('--freeze-to'))
        self.assertLess(calls.index('web:stop'), calls.index('--freeze-to'))
        self.assertLess(calls.index('--prepare-vault'), calls.index('--apply'))
        self.assertLess(calls.index('--apply'), calls.index('--probe-primary'))
        self.assertTrue(result['required'] and result['config'])
        self.assertTrue(result['web_enabled'] and result['worker_enabled'])

    def test_resume_existing_commit_is_checked_without_reinitialization(self):
        result = self.run_flow(resume=True, initialized=True, partial=True)
        self.assertNotIn('--apply', result['calls'])
        self.assertNotIn('--prepare-schema', result['calls'])
        self.assertTrue(result['config'])
        self.assertIn('start-worker', result['calls'])

    def test_uncertain_commit_never_restarts_or_selects_sql(self):
        result = self.run_flow(fail_load=True)
        self.assertTrue(result['initialized'], result)
        self.assertFalse(result['web_enabled'] or result['worker_enabled'])
        self.assertFalse(result['required'] or result['config'])
        self.assertNotIn('web:start', result['calls'])

    def test_integral_mismatch_keeps_tasks_disabled_and_flags_absent(self):
        result = self.run_flow(fail_verify=True)
        self.assertTrue(result['initialized'])
        self.assertFalse(result['web_enabled'] or result['worker_enabled'])
        self.assertFalse(result['required'] or result['config'])

    def test_backup_failure_never_pauses_services(self):
        result = self.run_flow(fail_backup=True)
        self.assertFalse(any(call.startswith('disable:') for call in result['calls']))
        self.assertNotIn('--apply', result['calls'])

    def test_stop_failure_before_load_reenables_previous_tasks(self):
        result = self.run_flow(fail_stop=True)
        self.assertTrue(result['web_enabled'] and result['worker_enabled'])
        self.assertNotIn('--apply', result['calls'])

    def test_busy_worker_is_never_killed_and_web_is_not_restarted(self):
        result = self.run_flow(busy=True)
        self.assertNotIn('web:stop', result['calls'])
        self.assertNotIn('web:start', result['calls'])
        self.assertNotIn('--apply', result['calls'])

    def test_selected_newer_sql_is_only_audited_without_pause_or_replay(self):
        result = self.run_flow(resume=True, initialized=True, revision=7)
        self.assertNotIn('--apply', result['calls'])
        self.assertNotIn('--freeze-to', result['calls'])
        self.assertFalse(any(call.startswith('disable:') for call in result['calls']))
        self.assertIn('--probe-primary', result['calls'])

    def test_bad_existing_flag_is_not_overwritten(self):
        result = self.run_flow(resume=True, initialized=True, revision=7, bad_flag=True)
        self.assertNotIn('--apply', result['calls'])
        self.assertNotIn('--probe-primary', result['calls'])

    def test_batch_with_both_environments_probes_web_python_before_load(self):
        result = self.run_flow(batch=True)
        probes = [call for call in result['calls'] if call.startswith('worker-python:')]
        self.assertEqual(len(probes), 1, result)
        self.assertTrue(probes[0].endswith(str(Path('.venv31410') / 'Scripts/python.exe')), result)
        self.assertLess(result['calls'].index(probes[0]), result['calls'].index('--apply'))
        self.assertTrue(result['initialized'] and result['config'], result)


if __name__ == '__main__':
    unittest.main()
