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
SCRIPT = ROOT / 'scripts/database/activate_switch_firmware_inventory.ps1'
POWERSHELL = shutil.which('powershell.exe')


@unittest.skipUnless(POWERSHELL, 'Windows PowerShell required')
class FirmwareInventoryActivationPowerShellTest(unittest.TestCase):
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
            self.assertIn(b'Nunca voltar automaticamente ao SQLite', result.stdout)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_wrong_machine_fails_before_sql_tasks_and_account_checks(self):
        result = self.run_script('-File', str(SCRIPT))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'Execute somente no Rigel', result.stderr)
        self.assertNotIn(b'Senha:', result.stdout + result.stderr)

    def workflow(self, *, empty=False, fail_load=False, retired=False, partial=False,
                 bad_flag=False, fail_health=False, fail_stop=False, changed_source=False,
                 fresh=False, bad_context=False, revision=1, bad_projection=False, schema_absent=False,
                 bad_digest=False, bad_final=False, selected=False, running_update=False):
        source = SCRIPT.read_text(encoding='utf-8')
        # Execute the actual workflow, replacing all production boundaries with local fakes.
        body = source[source.index("$stage = 'preparacao'"):]
        assert_file = source.split('function Assert-File {', 1)[1].split('function Assert-PrivateFolder', 1)[0]
        ensure_flag = source.split('function Ensure-Flag {', 1)[1].split('\n\nforeach ($path', 1)[0]
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            root = Path(directory)
            folder = root / 'switch-firmware-inventory-cutover-20261214_170000_123'
            folder.mkdir()
            (folder / 'sentinel.dump').write_bytes(b'synthetic dump')
            (folder / 'inventario-firmware-antes-corte.json').write_bytes(b'synthetic metadata')
            (folder / 'inventario-firmware.json').write_bytes(b'synthetic metadata')
            original = root / 'source.json'
            (folder / 'contexto.json').write_text(json.dumps({'version': 1,
                'source': str(original) if not bad_context else 'different', 'ensaio_digest': 'a' * 64,
                'digest': 'b' * 64, 'source_sha256': hashlib.sha256(b'synthetic metadata').hexdigest()}))
            withdrawn = folder / 'inventario-firmware-retirado.json'
            (withdrawn if retired else original).write_bytes(b'synthetic metadata')
            if changed_source:
                original.write_bytes(b'concurrent change')
            required = root / 'required.json'
            config = root / 'config.json'
            if partial or retired or selected:
                required.write_text('{"version":1}')
            if retired or selected:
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
            setup += '\n$changedSource = $' + str(changed_source).lower()
            setup += '\n$revision = ' + str(revision)
            setup += '\n$badDigest = $' + str(bad_digest).lower() + '\n$badFinal = $' + str(bad_final).lower()
            setup += '\n$runningUpdate = $' + str(running_update).lower()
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
        } elseif ($_ -like '*build_snapshot*') {
            '{"digest_carga":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}'
        } elseif ($_ -like '*jobs_em_execucao*') {
            if ($runningUpdate) { $global:LASTEXITCODE=1 }
            '{"jobs_em_execucao":false}'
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
        $index = [array]::IndexOf($Arguments, '--freeze-to')
        [IO.File]::WriteAllText($Arguments[$index + 1], 'synthetic metadata')
        return [pscustomobject]@{digest_carga=('b' * 64)}
    }
    if ($Arguments -contains '--check-source') {
        if ($changedSource) { throw 'Synthetic group change' }
        return [pscustomobject]@{grupo_atual_confere=$true}
    }
    if (($Arguments -contains '--source') -and -not ($Arguments -contains '--check-database') -and -not ($Arguments -contains '--apply')) {
        if (($Arguments -join ' ') -like '*antes-corte.json*') { return [pscustomobject]@{digest_carga=('b' * 64)} }
        return [pscustomobject]@{digest_carga=$(if ($badDigest) { 'different' } else { $ExpectedDigest })}
    }
    if ($Arguments -contains '--apply') {
        if ($failLoad) { throw 'Synthetic failed commit' }
        $script:initialized = $true
        return [pscustomobject]@{modo='carga_sql_confirmada'; commit_executado=$true}
    }
    if ($Arguments -contains '--verify-source') {
        return [pscustomobject]@{revisao=$revision;digest_carga=$loadDigest;conteudo_integral_confere_com_origem=$true;relatorio_sql_validado=(-not $badProjection);projecoes_normalizadas_conferidas=(-not $badProjection)}
    }
    return [pscustomobject]@{autoridade_inicializada=$script:initialized;destino_vazio=(-not $script:initialized);revisao=$revision;relatorio_sql_validado=($script:initialized -and -not $badFinal -and -not $badProjection);projecoes_normalizadas_conferidas=(-not $badFinal -and -not $badProjection)}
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
                candidates = list(root.glob('switch-firmware-inventory-cutover-*/inventario-firmware-retirado.json'))
                withdrawn = candidates[0] if candidates else withdrawn
            state = {'source': original.exists(), 'retired': withdrawn.exists(),
                     'required': required.read_text() if required.exists() else None,
                     'config': config.read_text() if config.exists() else None}
            return result, calls, state


    def test_resume_confirms_existing_authority_without_repeating_load_or_removing_shared_file(self):
        result, calls, state = self.workflow()
        self.assertEqual(result.returncode, 0, repr((calls, result.stdout, result.stderr)))
        self.assertFalse(any('--apply' in call for call in calls))
        self.assertNotIn('pg:psql.exe', calls)
        self.assertNotIn('pg:pg_dump.exe', calls)
        self.assertTrue(state['source'])
        self.assertFalse(state['retired'])
        self.assertEqual(state['config'], '{"backend":"postgresql"}')
        self.assertLess(next(i for i, call in enumerate(calls) if '--verify-source' in call),
                        calls.index('task:enable'))

    def test_new_cutover_freezes_group_after_stop_and_loads_once(self):
        result, calls, state = self.workflow(fresh=True, empty=True, schema_absent=True)
        self.assertEqual(result.returncode, 0, repr((calls, result.stdout, result.stderr)))
        loads = [call for call in calls if '--apply' in call]
        self.assertEqual(len(loads), 1)
        self.assertIn('--source', loads[0])
        self.assertIn('--expected-digest ' + 'b' * 64, loads[0])
        self.assertLess(calls.index('web:stop'), next(i for i, c in enumerate(calls) if '--freeze-to' in c))
        self.assertLess(calls.index('pg:psql.exe'), calls.index(loads[0]))
        self.assertTrue(state['source'])
        self.assertFalse(state['retired'])

    def test_empty_destination_resume_can_load_once_only_without_flags(self):
        result, calls, state = self.workflow(empty=True)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        self.assertEqual(sum('--apply' in c for c in calls), 1)
        result, calls, state = self.workflow(empty=True, partial=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any('--apply' in c for c in calls))
        self.assertNotIn('web:start', calls)

    def test_failed_or_uncertain_commit_never_selects_backend_or_restarts_writers(self):
        result, calls, state = self.workflow(empty=True, fail_load=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('task:enable', calls)
        self.assertNotIn('web:start', calls)
        self.assertIsNone(state['config'])
        self.assertIsNone(state['required'])
        self.assertTrue(state['source'])

    def test_partial_flags_resume_without_loading_and_bad_flags_are_preserved(self):
        result, calls, state = self.workflow(partial=True)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        self.assertFalse(any('--apply' in c for c in calls))
        result, calls, state = self.workflow(bad_flag=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('task:enable', calls)
        self.assertEqual(state['required'], '{"version":2}')

    def test_changed_context_or_rehearsal_blocks_before_web_stop(self):
        for options in ({'bad_context': True}, {'fresh': True, 'bad_digest': True}):
            result, calls, state = self.workflow(**options)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('task:disable', calls)
            self.assertTrue(state['source'])

    def test_stop_or_source_conflict_never_attempts_load(self):
        for options in ({'fail_stop': True}, {'changed_source': True}):
            result, calls, state = self.workflow(**options)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(any('--apply' in c for c in calls))
            self.assertNotIn('task:enable', calls)
            self.assertTrue(state['source'])

    def test_newer_revision_or_invalid_projection_never_selects_backend(self):
        for options in ({'revision': 2}, {'bad_projection': True}):
            result, calls, state = self.workflow(**options)
            self.assertNotEqual(result.returncode, 0)
            self.assertIsNone(state['config'])
            self.assertNotIn('task:enable', calls)

    def test_already_selected_primary_with_new_collection_resumes_without_initial_snapshot_comparison(self):
        result, calls, state = self.workflow(selected=True, revision=2)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        self.assertFalse(any('--apply' in call or '--verify-source' in call for call in calls))
        self.assertIn('web:start', calls)
        self.assertEqual(state['config'], '{"backend":"postgresql"}')
        for options in ({'bad_projection': True}, {'bad_final': True}, {'bad_flag': True}):
            result, calls, state = self.workflow(selected=True, revision=2, **options)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('web:start', calls)
            self.assertFalse(any('--apply' in call for call in calls))

    def test_partial_selection_cannot_authorize_a_newer_revision_as_completed_cutover(self):
        result, calls, state = self.workflow(partial=True, revision=2)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('web:start', calls)
        self.assertFalse(any('--apply' in call for call in calls))
        self.assertIsNone(state['config'])

    def test_running_update_blocks_before_disabling_or_stopping_web(self):
        result, calls, state = self.workflow(running_update=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('task:disable', calls)
        self.assertNotIn('web:stop', calls)
        self.assertFalse(any('--apply' in call for call in calls))

    def test_health_or_final_validation_failure_preserves_selected_sql(self):
        for options in ({'fail_health': True}, {'bad_final': True}):
            result, calls, state = self.workflow(**options)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(state['config'], '{"backend":"postgresql"}')
            self.assertTrue(state['source'])
            self.assertNotIn(b'Snapshot UniFi em SQL exclusivo;', result.stdout)

    def test_cancel_before_load_recovers_previous_backend(self):
        result, calls, state = self.workflow(fresh=True, empty=True, fail_stop=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('task:enable', calls)
        self.assertIn('web:start', calls)
        self.assertFalse(any('--apply' in c for c in calls))


class FirmwareInventoryActivationContractTest(unittest.TestCase):
    def test_no_whole_file_retirement_or_automatic_fallback(self):
        script = SCRIPT.read_text(encoding='utf-8')
        for forbidden in ('Copy-Item -LiteralPath $source', 'Move-Item', 'Remove-Item', 'DROP ', 'ALTER ROLE', 'retirada_json', 'retirado.json'):
            self.assertNotIn(forbidden, script)
        for required in ("Invoke-Migration @('--freeze-to', $frozen)",
                         "Invoke-Migration @('--check-source', '--source', $frozen)",
                         "Invoke-Migration @('--check-database', '--verify-source'",
                         '[IO.FileMode]::CreateNew', '$identity.User.Value -ne $taskSid.Value',
                         '$acl.AreAccessRulesProtected', '$context.source_sha256 -ine $sourceHash'):
            self.assertIn(required, script)
        self.assertLess(script.index("Invoke-Migration @('--check-database', '--verify-source'"),
                        script.index('Ensure-Flag $required'))
        self.assertIn('if ($taskDisabled -and -not $loadAttempted)', script)


if __name__ == '__main__':
    unittest.main()
