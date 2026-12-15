import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/database/activate_replication_report.ps1'
POWERSHELL = shutil.which('powershell.exe')


@unittest.skipUnless(POWERSHELL, 'Windows PowerShell required')
class ReplicationReportActivationTest(unittest.TestCase):
    def run_ps(self, *args, cwd=ROOT):
        return subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', *args], cwd=cwd,
                              env=dict(os.environ, COMPUTERNAME='SYNTHETIC_NOT_RIGEL'),
                              capture_output=True, timeout=20)

    def test_parse_plan_and_wrong_machine_have_no_production_effects(self):
        path = str(SCRIPT).replace("'", "''")
        command = "$e=$null;$t=$null;[System.Management.Automation.Language.Parser]::ParseFile('" + path + "',[ref]$t,[ref]$e)|Out-Null;if($e.Count){exit 1}"
        self.assertEqual(self.run_ps('-Command', command).returncode, 0)
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            self.assertEqual(self.run_ps('-File', str(SCRIPT), '-SomentePlano', cwd=directory).returncode, 0)
            self.assertEqual(list(Path(directory).iterdir()), [])
        result = self.run_ps('-File', str(SCRIPT))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'Execute somente no Rigel', result.stderr)

    def workflow(self, *, fresh=False, empty=False, fail_load=False, partial=False,
                 retired=False, bad_context=False, bad_revision=False, fail_health=False,
                 fail_verify=False, fail_second_move=False):
        source = SCRIPT.read_text(encoding='utf-8')
        body = source[source.index("$stage = 'preparacao'"):]
        ensure = source.split('function Ensure-Flag {', 1)[1].split('\n\nforeach ($path', 1)[0]
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            root = Path(directory)
            folder = root / 'replication-report-cutover-20261215_120000_001'
            folder.mkdir()
            for name in ('sentinel.dump', 'bundle.json', 'origens.json', 'relatorio-replicacao.json'):
                (folder / name).write_bytes(b'synthetic metadata')
            (folder / 'contexto.json').write_text(json.dumps({'version': 1,
                'ensaio_digest': 'wrong' if bad_context else 'a' * 64}))
            original = {key: root / (key + '.json') for key in ('local', 'publica')}
            for key, path in original.items():
                (folder / (key + '-retirado.json') if retired else path).write_bytes(b'synthetic metadata')
            required, config = root / 'required.json', root / 'config.json'
            if partial or retired:
                required.write_text('{"version":1}')
            if retired:
                config.write_text('{"backend":"postgresql"}')
            values = {'backupRoot': root, 'BackupDirectory': folder, 'EnsaioDirectory': folder,
                      'required': required, 'config': config, 'localPath': original['local'],
                      'publicPath': original['publica'], 'trace': root / 'trace.json'}
            setup = '\n'.join('$' + key + "='" + str(value).replace("'", "''") + "'" for key, value in values.items())
            for key, value in {'fresh': fresh, 'empty': empty, 'failLoad': fail_load,
                               'badRevision': bad_revision, 'failHealth': fail_health,
                               'failVerify': fail_verify, 'failSecondMove': fail_second_move}.items():
                setup += '\n$' + key + '=$' + str(value).lower()
            setup += r'''
$Retomar = -not $fresh
$ExpectedDigest = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
$root=$backupRoot
$bin=$backupRoot
$ddl=Join-Path $root 'synthetic.sql'
$python='Invoke-FakePython'
$service='Invoke-FakeService'
$identity=[pscustomobject]@{User=[pscustomobject]@{Value='S-1-5-18'}}
$script:initialized = -not $empty
$script:calls=[Collections.Generic.List[string]]::new()
function Assert-File { param($Path) if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw 'Missing file' } }
function Assert-PrivateFolder { param($Path,$NamePattern) return $Path }
function Set-Acl { param($LiteralPath,$AclObject) $script:calls.Add('acl') }
function Protect-RetiredFile { param($Path) $script:calls.Add('protect') }
function Invoke-Pg {
    param($Tool,$Arguments)
    $script:calls.Add('pg:'+$Tool)
    if ($Tool -eq 'pg_dump.exe') {
        $index=[array]::IndexOf($Arguments,'--file')
        [IO.File]::WriteAllText($Arguments[$index+1], 'synthetic dump')
    }
}
function Read-Host { param($Prompt) return 'CONFIRMAR CARGA' }
function Disable-ScheduledTask { param($TaskName,$ErrorAction) $script:calls.Add('disable') }
function Enable-ScheduledTask { param($TaskName,$ErrorAction) $script:calls.Add('enable') }
function Invoke-FakeService { param($Action,$ProjectDir,$Port) $script:calls.Add('web:'+$Action) }
function Invoke-FakePython { process { $global:LASTEXITCODE=0; '{"parada_web_confirmada":true}' } }
function Invoke-WebRequest { param($Uri,[switch]$UseBasicParsing,$TimeoutSec) return @{StatusCode=200} }
if ($failHealth) {
    $script:ticks=0
    function Get-Date { $script:ticks++; return ([datetime]'2026-12-15').AddSeconds($script:ticks*121) }
}
function Invoke-State {
    param($Action,$Directory)
    $script:calls.Add('state:'+$Action)
    if ($Action -eq 'freeze') {
        [IO.File]::WriteAllText((Join-Path $Directory 'bundle.json'), 'synthetic metadata')
        [IO.File]::WriteAllText((Join-Path $Directory 'origens.json'), 'synthetic metadata')
    }
    if ($Action -eq 'verify') {
        if ($failVerify) { throw 'Source changed' }
        $hash=(Get-FileHash -LiteralPath (Join-Path $Directory 'bundle.json') -Algorithm SHA256).Hash
        return @{digest=('b'*64);sources=@{local=@{path=$localPath;sha256=$hash};publica=@{path=$publicPath;sha256=$hash}}}
    }
    if ($Action -eq 'backend') { return @{backend_replicacao='postgresql_exclusivo';fallback_json=$false} }
    return @{digest_carga=('b'*64)}
}
function Invoke-Migration {
    param([string[]]$Arguments)
    $script:calls.Add('migration:'+($Arguments -join ' '))
    if ($Arguments -contains '--apply') {
        if ($failLoad) { throw 'Synthetic commit failure' }
        $script:initialized=$true
        return @{modo='carga_sql_confirmada';commit_executado=$true}
    }
    if ($Arguments -contains '--verify-source') {
        return @{revisao=$(if($badRevision){2}else{1});digest_carga=('b'*64);relatorio_sql_validado=$true;conteudo_integral_confere_com_origem=$true}
    }
    if (-not ($Arguments -contains '--check-database')) { return @{digest_carga=$ExpectedDigest} }
    return @{autoridade_inicializada=$script:initialized;destino_vazio=(-not $script:initialized);relatorio_sql_validado=$script:initialized}
}
if ($failSecondMove) {
    function Move-Item {
        param($LiteralPath,$Destination,$ErrorAction)
        if ($LiteralPath -eq $publicPath) { throw 'Synthetic second move failure' }
        Microsoft.PowerShell.Management\Move-Item -LiteralPath $LiteralPath -Destination $Destination -ErrorAction Stop
    }
}
'''
            setup += '\nfunction global:' + str(root / 'pg_restore.exe') + ' { $global:LASTEXITCODE=0 }\n'
            setup += '\nfunction global:' + str(root / 'psql.exe') + " { $global:LASTEXITCODE=0; 'presente' }\n"
            fixture = root / 'workflow.ps1'
            fixture.write_text("$ErrorActionPreference='Stop'\nSet-StrictMode -Version Latest\n" + setup
                               + '\nfunction Ensure-Flag {' + ensure
                               + '\ntry { & {\n' + body + '\n} } finally {\n'
                               + "[pscustomobject]@{calls=@($script:calls.ToArray())}|ConvertTo-Json|Set-Content -LiteralPath $trace -Encoding UTF8\n}", encoding='utf-8-sig')
            result = self.run_ps('-File', str(fixture), cwd=root)
            trace = root / 'trace.json'
            calls = json.loads(trace.read_text(encoding='utf-8-sig'))['calls'] if trace.exists() else []
            state = {key: path.exists() for key, path in original.items()}
            state['config'] = config.read_text() if config.exists() else None
            state['required'] = required.read_text() if required.exists() else None
            return result, calls, state

    def test_resume_never_reloads_and_retires_both_sources_before_restart(self):
        result, calls, state = self.workflow()
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        self.assertFalse(any('--apply' in call for call in calls))
        self.assertEqual(calls.count('protect'), 2)
        self.assertLess(calls.index('protect'), calls.index('enable'))
        self.assertFalse(state['local'])
        self.assertFalse(state['publica'])

    def test_fresh_load_uses_new_backup_stops_before_freeze_and_loads_once(self):
        result, calls, state = self.workflow(fresh=True, empty=True)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        self.assertIn('pg:pg_dump.exe', calls)
        self.assertLess(calls.index('web:stop'), calls.index('state:freeze'))
        self.assertEqual(sum('--apply' in call for call in calls), 1)
        self.assertFalse(state['local'])

    def test_partial_flags_or_already_retired_sources_resume_without_load(self):
        for option in ({'partial': True}, {'retired': True}):
            result, calls, state = self.workflow(**option)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            self.assertFalse(any('--apply' in call for call in calls))
            self.assertEqual(state['config'], '{"backend":"postgresql"}')

    def test_commit_failure_blocks_writers_and_preserves_originals_without_flags(self):
        result, calls, state = self.workflow(empty=True, fail_load=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('enable', calls)
        self.assertTrue(state['local'])
        self.assertTrue(state['publica'])
        self.assertIsNone(state['config'])

    def test_bad_context_changed_source_or_new_revision_never_selects_sql(self):
        for options in ({'bad_context': True}, {'fail_verify': True}, {'bad_revision': True}):
            result, calls, state = self.workflow(**options)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('enable', calls)
            self.assertTrue(state['local'])
            self.assertIsNone(state['config'])

    def test_partial_retirement_failure_and_health_failure_never_restore_legacy(self):
        for options in ({'fail_second_move': True}, {'fail_health': True}):
            result, calls, state = self.workflow(**options)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(state['local'])
            self.assertEqual(state['config'], '{"backend":"postgresql"}')
            if options.get('fail_second_move'):
                self.assertTrue(state['publica'])
                self.assertNotIn('enable', calls)


class ReplicationReportActivationContractTest(unittest.TestCase):
    def test_private_backup_and_verification_before_flags_and_safe_move_before_restart(self):
        text = SCRIPT.read_text(encoding='utf-8')
        for forbidden in ('Remove-Item', 'DROP ', 'ALTER ROLE', '-Recurse'):
            self.assertNotIn(forbidden, text)
        self.assertLess(text.index('Set-Acl -LiteralPath $folder'), text.index("Invoke-Pg 'pg_dump.exe'"))
        self.assertLess(text.index("Invoke-Migration @('--check-database', '--verify-source'"), text.index('Ensure-Flag $required'))
        self.assertLess(text.index('$resolvedFolder.StartsWith($backupRoot'), text.index('Move-Item -LiteralPath $source'))
        self.assertLess(text.index('Protect-RetiredFile $retired'), text.index('Enable-ScheduledTask'))
        self.assertIn("if ($schema[0] -eq 'ausente')", text)
        self.assertIn('require_stopped_web()', text)


if __name__ == '__main__':
    unittest.main()
