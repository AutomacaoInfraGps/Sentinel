"""Cutover parser, guards and mocked resume workflow; no production execution."""

import json
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/database/activate_server_observation.ps1'
POWERSHELL = shutil.which('powershell.exe')


@unittest.skipUnless(POWERSHELL, 'Windows PowerShell required')
class ServerObservationActivationPowerShellTest(unittest.TestCase):
    def run_script(self, *arguments, cwd=None):
        return subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', *arguments],
            env=dict(os.environ, COMPUTERNAME='SYNTHETIC_NOT_RIGEL'),
            cwd=cwd or ROOT, capture_output=True, timeout=20)

    def test_script_parses_without_execution(self):
        path = str(SCRIPT).replace("'", "''")
        command = ("$e=$null; $t=$null; "
                   "[System.Management.Automation.Language.Parser]::ParseFile('" + path +
                   "',[ref]$t,[ref]$e) | Out-Null; if ($e.Count) { exit 1 }")
        result = self.run_script('-Command', command)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))

    def test_plan_needs_no_dependencies_and_creates_no_files(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            result = self.run_script('-File', str(SCRIPT), '-SomentePlano', cwd=directory)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            self.assertIn(b'Nunca voltar automaticamente ao JSON', result.stdout)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_wrong_machine_fails_before_sql_tasks_and_account_checks(self):
        result = self.run_script('-File', str(SCRIPT))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'Execute somente no Rigel', result.stderr)
        self.assertNotIn(b'Senha:', result.stdout + result.stderr)

    def workflow(self, *, empty=False, fail_load=False, retired=False, partial=False,
                 bad_flag=False, fail_health=False, fail_stop=False, changed_source=False,
                 fresh=False, bad_context=False, revision=1, bad_projection=False, schema_absent=False,
                 bad_digest=False, bad_final=False, partial_retirement=False):
        source = SCRIPT.read_text(encoding='utf-8')
        # Execute the actual workflow, replacing all production boundaries with local fakes.
        body = source[source.index("$stage = 'preparacao'"):]
        assert_file = source.split('function Assert-File {', 1)[1].split('function Assert-PrivateFolder', 1)[0]
        ensure_flag = source.split('function Ensure-Flag {', 1)[1].split('\n\nforeach ($path', 1)[0]
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            root = Path(directory)
            folder = root / 'server-observation-cutover-20261214_170000_123'
            folder.mkdir()
            (folder / 'sentinel.dump').write_bytes(b'synthetic dump')
            (folder / 'observacoes-servidores-antes-corte.json').write_bytes(b'synthetic metadata')
            (folder / 'observacoes-servidores.json').write_bytes(b'synthetic metadata')
            original = root / 'native'
            original.mkdir()
            (original / '_monitor_status.json').write_bytes(b'synthetic control')
            (folder / 'contexto.json').write_text(json.dumps({'version': 1,
                'source': str(original) if not bad_context else 'different', 'ensaio_digest': 'a' * 64,
                'digest': 'b' * 64, 'source_sha256': hashlib.sha256(b'synthetic metadata').hexdigest()}))
            withdrawn = folder / 'observacoes-servidores-retiradas'
            if retired or partial_retirement:
                withdrawn.mkdir()
            for index, name in enumerate(('a' * 64 + '.json', 'b' * 64 + '.json')):
                target = withdrawn if retired or (partial_retirement and index == 0) else original
                (target / name).write_bytes(b'synthetic metadata')
            if changed_source:
                (original / ('a' * 64 + '.json')).write_bytes(b'concurrent change')
            required = root / 'required.json'
            config = root / 'config.json'
            if partial or retired:
                required.write_text('{"version":1}')
            if retired:
                config.write_text('{"backend":"postgresql"}')
            if bad_flag:
                required.write_text('{"version":2}')
            values = {name: str(path).replace("'", "''") for name, path in {
                'backupRoot': root, 'BackupDirectory': folder, 'source': original,
                'required': required, 'config': config, 'trace': root / 'trace.json'}.items()}
            setup = '\n'.join("$" + name + " = '" + value + "'" for name, value in values.items())
            setup += '\n$empty = $' + str(empty).lower() + '\n$failLoad = $' + str(fail_load).lower()
            setup += '\n$failHealth = $' + str(fail_health).lower() + '\n$failStop = $' + str(fail_stop).lower()
            setup += '\n$fresh = $' + str(fresh).lower() + '\n$badProjection = $' + str(bad_projection).lower()
            setup += '\n$revision = ' + str(revision)
            setup += '\n$badDigest = $' + str(bad_digest).lower() + '\n$badFinal = $' + str(bad_final).lower()
            setup += r'''
$Retomar = -not $fresh
$EnsaioDirectory = $BackupDirectory
$ExpectedDigest = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
$root = $backupRoot
$ddl = Join-Path $root 'synthetic.sql'
$python = 'Invoke-FakePython'
$service = 'Invoke-FakeService'
$bin = $backupRoot
$script:calls = [Collections.Generic.List[string]]::new()
$script:initialized = -not $empty
$identity = [pscustomobject]@{User=[pscustomobject]@{Value='S-1-5-18'}}
function Assert-PrivateFolder { param($Path, $NamePattern) return $Path }
function Set-Acl { param($LiteralPath, $AclObject) $script:calls.Add('acl:retired') }
function Invoke-Pg {
    param($Tool, $Arguments)
    $script:calls.Add('pg:' + $Tool)
    if ($Tool -eq 'pg_dump.exe') {
        $index = [array]::IndexOf($Arguments, '--file')
        [IO.File]::WriteAllText($Arguments[$index + 1], 'synthetic fresh dump')
    }
}
function Invoke-FakePython {
    process {
        $global:LASTEXITCODE = 0
        if ($_ -like '*SOURCE_PATH*') {
            $source
        } elseif ($_ -like '*read_bundle*') {
            '{"digest_carga":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","arquivos_observacao":2}'
        } elseif ($_ -like '*require_stopped_web*') {
            if ($failStop) { $global:LASTEXITCODE=1 }
            '{"parada_web_confirmada":true}'
        }
        else { '{"selecao_sql_confirmada":true}' }
    }
}
function Read-Host { return 'CONFIRMAR CARGA' }
function Invoke-FakeService { param($Action, $ProjectDir, $Port) $script:calls.Add('web:' + $Action) }
function Disable-ScheduledTask { param($TaskName, $ErrorAction) $script:calls.Add('task:disable') }
function Enable-ScheduledTask { param($TaskName, $ErrorAction) $script:calls.Add('task:enable') }
function Invoke-WebRequest { param($Uri, [switch]$UseBasicParsing, $TimeoutSec) return @{StatusCode=200} }
$script:ticks = 0
if ($failHealth) {
    function Get-Date { $script:ticks++; return ([datetime]'2026-12-14').AddSeconds($script:ticks * 121) }
}
function Invoke-Migration {
    param([string[]]$Arguments)
    $script:calls.Add('migration:' + ($Arguments -join ' '))
    if ($Arguments -contains '--freeze-to') {
        $path = $Arguments[[array]::IndexOf($Arguments, '--freeze-to') + 1]
        [IO.File]::WriteAllText($path, 'synthetic metadata')
        return [pscustomobject]@{digest_carga=$ExpectedDigest; arquivos_observacao=2}
    }
    if ($Arguments -contains '--verify-native') {
        $path = $Arguments[[array]::IndexOf($Arguments, '--retired-directory') + 1]
        $native = @(Get-ChildItem -LiteralPath $source -File | Where-Object { $_.Name -cmatch '^[0-9a-f]{64}\.json$' })
        $old = @(Get-ChildItem -LiteralPath $path -File | Where-Object { $_.Name -cmatch '^[0-9a-f]{64}\.json$' })
        foreach ($file in @($native) + @($old)) {
            if ([IO.File]::ReadAllText($file.FullName) -cne 'synthetic metadata') { throw 'Changed source' }
        }
        if ($native.Count + $old.Count -ne 2) { throw 'Missing observation' }
        return [pscustomobject]@{origem_nativa_confere=$true; arquivos_nativos_presentes=$native.Count; arquivos_retirados_confirmados=$old.Count}
    }
    if (($Arguments -contains '--source') -and -not ($Arguments -contains '--check-database') -and -not ($Arguments -contains '--apply')) {
        return [pscustomobject]@{digest_carga=$(if ($badDigest) { 'different' } else { $ExpectedDigest })}
    }
    if ($Arguments -contains '--apply') {
        if ($failLoad) { throw 'Synthetic failed commit' }
        $script:initialized = $true
        return [pscustomobject]@{modo='carga_sql_confirmada'; commit_executado=$true}
    }
    if ($Arguments -contains '--verify-source') {
        return [pscustomobject]@{revisao=$revision;digest_carga=$loadDigest;conteudo_integral_confere_com_origem=$true;relatorio_sql_validado=(-not $badProjection)}
    }
    return [pscustomobject]@{autoridade_inicializada=$script:initialized;destino_vazio=(-not $script:initialized);relatorio_sql_validado=($script:initialized -and -not $badFinal)}
}
'''
            # pg_restore --list is a native boundary; intercept its exact executable path.
            setup += "\nfunction global:" + str(root / 'pg_restore.exe') + " { $global:LASTEXITCODE=0 }\n"
            schema = 'ausente' if schema_absent else 'presente'
            setup += "\nfunction global:" + str(root / 'psql.exe') + " { $global:LASTEXITCODE=0; '" + schema + "' }\n"
            script = ("$ErrorActionPreference='Stop'\nSet-StrictMode -Version Latest\n" + setup +
                      '\nfunction Assert-File {' + assert_file + '\nfunction Ensure-Flag {' + ensure_flag +
                      '\ntry { & {\n' + body + '\n} } finally {\n' +
                      '[pscustomobject]@{calls=@($script:calls.ToArray())} | ConvertTo-Json -Depth 4 | '
                      'Set-Content -LiteralPath $trace -Encoding UTF8\n}\n')
            fixture = root / 'workflow.ps1'
            fixture.write_text(script, encoding='utf-8')
            result = self.run_script('-File', str(fixture), cwd=root)
            trace_file = root / 'trace.json'
            calls = json.loads(trace_file.read_text(encoding='utf-8-sig'))['calls'] if trace_file.exists() else []
            if fresh:
                candidates = list(root.glob('server-observation-cutover-*/observacoes-servidores-retiradas'))
                withdrawn = candidates[0] if candidates else withdrawn
            state = {'source': bool(list(original.glob('[ab]*.json'))), 'retired': bool(list(withdrawn.glob('[ab]*.json'))),
                     'control_preserved': (original / '_monitor_status.json').read_bytes() == b'synthetic control',
                     'required': required.read_text() if required.exists() else None,
                     'config': config.read_text() if config.exists() else None}
            return result, calls, state

    def test_confirmed_load_is_not_repeated_on_resume(self):
        result, calls, state = self.workflow()
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        self.assertFalse(any('--apply' in call for call in calls))
        self.assertIn('task:enable', calls)
        self.assertFalse(state['source'])
        self.assertTrue(state['retired'])
        self.assertLess(calls.index('acl:retired'), calls.index('task:enable'))
        self.assertTrue(state['control_preserved'])

    def test_partial_native_retirement_resumes_without_reloading_or_moving_monitor_controls(self):
        result, calls, state = self.workflow(partial=True, partial_retirement=True)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        self.assertFalse(any('--apply' in call for call in calls))
        self.assertFalse(state['source'])
        self.assertTrue(state['retired'])
        self.assertTrue(state['control_preserved'])

    def test_empty_authority_is_checked_before_single_explicit_resume_load(self):
        result, calls, state = self.workflow(empty=True)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        loads = [call for call in calls if '--apply' in call]
        self.assertEqual(len(loads), 1)
        self.assertLess(calls.index('migration:--check-database'), calls.index(loads[0]))
        self.assertTrue(state['retired'])

    def test_failed_load_keeps_task_disabled_and_never_retires_json_or_creates_flags(self):
        result, calls, state = self.workflow(empty=True, fail_load=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('task:enable', calls)
        self.assertNotIn('web:start', calls)
        self.assertTrue(state['source'])
        self.assertIsNone(state['required'])
        self.assertIsNone(state['config'])

    def test_partial_flags_or_already_retired_source_can_resume_without_reloading(self):
        for options in ({'partial': True}, {'retired': True}):
            with self.subTest(options=options):
                result, calls, state = self.workflow(**options)
                self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
                self.assertFalse(any('--apply' in call for call in calls))
                self.assertEqual(state['required'], '{"version":1}')
                self.assertEqual(state['config'], '{"backend":"postgresql"}')

    def test_unexpected_existing_flag_is_not_overwritten_and_web_is_not_enabled(self):
        result, calls, state = self.workflow(bad_flag=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('task:enable', calls)
        self.assertTrue(state['source'])
        self.assertEqual(state['required'], '{"version":2}')

    def test_health_failure_keeps_sql_selected_and_does_not_restore_json(self):
        result, calls, state = self.workflow(fail_health=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(state['source'])
        self.assertTrue(state['retired'])
        self.assertEqual(state['required'], '{"version":1}')
        self.assertEqual(state['config'], '{"backend":"postgresql"}')
        self.assertEqual(calls.count('web:start'), 1)

    def test_stop_failure_or_source_change_blocks_sql_and_keeps_writers_disabled(self):
        for options in ({'fail_stop': True}, {'changed_source': True}):
            with self.subTest(options=options):
                result, calls, state = self.workflow(**options)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any('--apply' in call for call in calls))
                self.assertNotIn('task:enable', calls)
                self.assertTrue(state['source'])
                self.assertIsNone(state['config'])

    def test_initial_cutover_makes_fresh_dump_and_applies_schema_before_loading(self):
        result, calls, state = self.workflow(fresh=True, empty=True, schema_absent=True)
        self.assertEqual(result.returncode, 0, repr((calls, result.stdout, result.stderr)))
        self.assertIn('pg:pg_dump.exe', calls)
        self.assertIn('pg:psql.exe', calls)
        self.assertLess(calls.index('pg:pg_dump.exe'), calls.index('pg:psql.exe'))
        loads = [c for c in calls if '--apply' in c]
        self.assertEqual(len(loads), 1)
        self.assertIn('--expected-digest ' + 'b' * 64, loads[0])
        self.assertLess(calls.index('web:stop'), calls.index('pg:psql.exe'))
        self.assertFalse(state['source'])
        self.assertTrue(state['retired'])

    def test_resume_with_existing_schema_never_reapplies_ddl_or_reloads(self):
        result, calls, _ = self.workflow()
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        self.assertNotIn('pg:psql.exe', calls)
        self.assertNotIn('pg:pg_dump.exe', calls)
        self.assertFalse(any('--apply' in c for c in calls))

    def test_changed_context_blocks_before_stopping_web(self):
        result, calls, state = self.workflow(bad_context=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('task:disable', calls)
        self.assertTrue(state['source'])

    def test_newer_revision_or_bad_projection_does_not_select_sql_or_retire_json(self):
        for options in ({'revision': 2}, {'bad_projection': True}):
            result, calls, state = self.workflow(**options)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('task:enable', calls)
            self.assertTrue(state['source'])
            self.assertIsNone(state['config'])

    def test_changed_rehearsal_digest_blocks_before_backup_schema_or_web_stop(self):
        result, calls, state = self.workflow(fresh=True, empty=True, bad_digest=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(c.startswith('pg:') for c in calls))
        self.assertNotIn('task:disable', calls)
        self.assertTrue(state['source'])
        self.assertIsNone(state['config'])

    def test_initial_stop_failure_recovers_legacy_without_attempting_load(self):
        result, calls, state = self.workflow(fresh=True, empty=True, fail_stop=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('task:enable', calls)
        self.assertIn('web:start', calls)
        self.assertFalse(any('--apply' in c for c in calls))
        self.assertTrue(state['source'])
        self.assertIsNone(state['config'])

    def test_resume_before_schema_applies_ddl_once_before_readonly_destination_check(self):
        result, calls, _ = self.workflow(empty=True, schema_absent=True)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        self.assertEqual(calls.count('pg:psql.exe'), 1)
        self.assertLess(calls.index('pg:psql.exe'), calls.index('migration:--check-database'))
        self.assertNotIn('pg:pg_dump.exe', calls)

    def test_final_invalid_authority_never_claims_success_or_restores_json(self):
        result, calls, state = self.workflow(bad_final=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'conferencia_final', result.stdout)
        self.assertNotIn(b'Relatorio de conectividade dos servidores em SQL exclusivo;', result.stdout)
        self.assertFalse(state['source'])
        self.assertTrue(state['retired'])
        self.assertEqual(state['config'], '{"backend":"postgresql"}')


class ServerObservationActivationContractTest(unittest.TestCase):
    def setUp(self):
        self.script = SCRIPT.read_text(encoding='utf-8')

    def test_context_confirmation_and_fresh_private_dump(self):
        for guard in ('WindowsBuiltInRole]::Administrator', '$identity.User.Value -ne $taskSid.Value',
                      '-cne $confirmation', '$acl.AreAccessRulesProtected', '-notin $allowed'):
            self.assertIn(guard, self.script)
        self.assertIn("Invoke-Pg 'pg_dump.exe'", self.script)
        self.assertLess(self.script.index('Set-Acl -LiteralPath $folder'),
                        self.script.index("Invoke-Pg 'pg_dump.exe'"))
        self.assertNotIn('Copy-Item -LiteralPath $previousDump', self.script)
        self.assertIn('--list $dump', self.script)
        self.assertIn('$context.source_sha256 -ine $sourceHash', self.script)
        self.assertLess(self.script.index('web; congela observacoes'), self.script.index("$stage = 'preparacao'"))
        self.assertLess(self.script.index("$stage = 'parada_web'"), self.script.index("$copied = Invoke-Migration @('--freeze-to'"))
        self.assertIn("-cne 'CONFIRMAR CARGA'", self.script)

    def test_no_destructive_cleanup_or_automatic_json_fallback_after_load(self):
        for forbidden in ('Remove-Item', 'DROP ', 'ALTER ROLE', 'Restore-Item'):
            self.assertNotIn(forbidden, self.script)
        self.assertIn('if ($taskDisabled -and -not $loadAttempted)', self.script)
        self.assertIn('[IO.FileMode]::CreateNew', self.script)

    def test_sql_confirmation_precedes_flags_and_retirement_precedes_task_enable(self):
        self.assertLess(self.script.index("Invoke-Migration @('--check-database', '--verify-source'"),
                        self.script.index('Ensure-Flag $required'))
        self.assertLess(self.script.index('$resolvedFolder.StartsWith($backupRoot'),
                        self.script.index('Move-Item -LiteralPath $file.FullName'))
        self.assertLess(self.script.index('Move-Item -LiteralPath $file.FullName'),
                        self.script.index('Enable-ScheduledTask'))
        self.assertIn("'--verify-native'", self.script)
        self.assertLess(self.script.index('Set-Acl -LiteralPath $file.FullName'),
                        self.script.index('Enable-ScheduledTask'))

    def test_ddl_only_when_absent_and_load_only_after_empty_destination(self):
        block = self.script.split("$stage = 'ddl_047'", 1)[0]
        self.assertTrue(block.rstrip().endswith("if ($schema[0] -eq 'ausente') {"))
        self.assertIn('if (-not $destination.autoridade_inicializada)', self.script)
        self.assertIn('$destination.destino_vazio', self.script)
        self.assertIn('require_stopped_web()', self.script)
        self.assertIn('$context.source -cne $source', self.script)
        self.assertIn('$context.ensaio_digest -cne $ExpectedDigest', self.script)


if __name__ == '__main__':
    unittest.main()
