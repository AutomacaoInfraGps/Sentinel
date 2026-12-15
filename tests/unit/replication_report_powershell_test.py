import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
POWERSHELL = shutil.which('powershell.exe')
HELPER = ROOT / 'scripts/replicacao/ReplicationPublication.ps1'
MAIN = ('Replicacao_Servers.ps1', 'Replicacao_Final.ps1')
LEGACY = ('scripts/Replicacao_Servers.ps1', 'scripts/replicacao/Replicacao_Direto.ps1',
          'scripts/replicacao/Replicacao_JSON.ps1', 'scripts/replicacao/Replicacao_Simple.ps1',
          'scripts/replicacao/Replicacao_Simples.ps1')


@unittest.skipUnless(POWERSHELL, 'Windows PowerShell required')
class ReplicationReportPowerShellTest(unittest.TestCase):
    def run_ps(self, script, cwd=ROOT):
        return subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', '-File', str(script)],
                              cwd=cwd, env=dict(os.environ, COMPUTERNAME='SYNTHETIC_NOT_RIGEL'),
                              capture_output=True, timeout=20)

    def test_all_scripts_parse_without_execution(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            script = Path(directory) / 'parse.ps1'
            lines = []
            for path in (HELPER, *(ROOT / name for name in MAIN + LEGACY)):
                quoted = str(path).replace("'", "''")
                lines.append("$e=$null; $t=$null; [System.Management.Automation.Language.Parser]::ParseFile('"
                             + quoted + "',[ref]$t,[ref]$e) | Out-Null; if ($e.Count) { exit 1 }")
            script.write_text('\n'.join(lines), encoding='utf-8-sig')
            result = self.run_ps(script)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))

    def workflow(self, name, *, exit_code=0, empty=False, fail_commit=False, primary=True):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            root = Path(directory)
            original = (ROOT / name).read_text(encoding='utf-8-sig')
            # Keep the actual collector body but share its helper functions with test boundary fakes.
            original = original.replace(". (Join-Path $PSScriptRoot 'scripts\\replicacao\\ReplicationPublication.ps1')", '')
            target = root / name
            target.write_text(original, encoding='utf-8-sig')
            fixture = root / 'fixture.ps1'
            helper = str(HELPER).replace("'", "''")
            setup = "$ErrorActionPreference='Stop'\n. '" + helper + "'\n"
            setup += '$primary=$' + str(primary).lower() + '\n$empty=$' + str(empty).lower()
            setup += '\n$failCommit=$' + str(fail_commit).lower() + '\n$collectionCode=' + str(exit_code) + '\n'
            setup += r'''
$global:events = [Collections.Generic.List[string]]::new()
function Test-ReplicationSqlSelected { param($ProjectRoot) return $primary }
function Invoke-ReplicationBridge {
    param($ProjectRoot, $Arguments, $InputJson)
    if ($Arguments -contains '--prepare') {
        $global:events.Add('prepare')
        $index = [array]::IndexOf($Arguments, '--source')
        return @{version=1;source=$Arguments[$index+1];revision=1;binding='synthetic'}
    }
    $global:events.Add('publish')
    $envelope = $InputJson | ConvertFrom-Json
    if ($envelope.receipt.revision -ne 1 -or -not $envelope.payload) { throw 'Bad envelope' }
    if ($failCommit) { throw 'Synthetic failed commit' }
    return @{publicacao_sql_confirmada=$true;revisao=2}
}
function repadmin {
    $global:events.Add('collect')
    $global:LASTEXITCODE=$collectionCode
    if ($empty) { return @() }
    'Source DSA'
    'DSA Origem'
    'SYNTHETIC 01m:00s 0 / 2 0'
    'Destination DSA'
    'DSA Destino'
    'SYNTHETIC 01m:00s 0 / 2 0'
}
function Out-File {
    if ($primary) { throw 'Unexpected operational artifact write' }
    $global:events.Add('legacy:file')
}
function New-Item {
    if ($primary) { throw 'Unexpected directory creation in SQL mode' }
    $global:events.Add('legacy:directory')
}
function Start-Process {
    if ($primary) { throw 'Unexpected browser launch in SQL mode' }
}
'''
            command = "& '" + str(target).replace("'", "''") + "'"
            fixture.write_text(setup + '\ntry { ' + command + " } catch { Write-Host ('FAILED: ' + $_.Exception.Message); exit 1 } finally {\n"
                               + "Write-Host ('TRACE:' + (ConvertTo-Json -Compress -InputObject @($global:events.ToArray())))\n}",
                               encoding='utf-8-sig')
            result = self.run_ps(fixture, root)
            output = result.stdout.decode(errors='replace')
            trace = next((line[6:] for line in output.splitlines() if line.startswith('TRACE:')), '[]')
            return result, json.loads(trace), set(path.name for path in root.iterdir())

    def test_actual_collectors_prepare_before_collection_and_publish_without_files(self):
        for name in MAIN:
            with self.subTest(script=name):
                result, events, files = self.workflow(name)
                self.assertEqual(result.returncode, 0, repr((result.stdout, result.stderr)))
                self.assertEqual(events, ['prepare', 'collect', 'publish'])
                self.assertEqual(files, {name, 'fixture.ps1'})

    def test_collection_error_empty_parse_or_failed_commit_never_falls_back_to_files(self):
        for name in MAIN:
            for options in ({'exit_code': 1}, {'empty': True}, {'fail_commit': True}):
                with self.subTest(script=name, **options):
                    result, events, files = self.workflow(name, **options)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(events[:2], ['prepare', 'collect'])
                    self.assertEqual('publish' in events, bool(options.get('fail_commit')))
                    self.assertEqual(files, {name, 'fixture.ps1'})

    def test_actual_collectors_keep_legacy_file_publication_without_python_or_sql(self):
        for name, file_count in (('Replicacao_Servers.ps1', 3), ('Replicacao_Final.ps1', 1)):
            result, events, _ = self.workflow(name, primary=False)
            self.assertEqual(result.returncode, 0, repr((result.stdout, result.stderr)))
            self.assertNotIn('prepare', events)
            self.assertNotIn('publish', events)
            self.assertEqual(events.count('collect'), 1)
            self.assertEqual(events.count('legacy:file'), file_count)

    def test_guarded_archived_scripts_stop_before_any_collection_or_directory_write(self):
        for name in LEGACY:
            text = '\n'.join(line for line in (ROOT / name).read_text(encoding='utf-8-sig').splitlines()
                             if not line.lstrip().startswith('#'))
            guard = text.index('Assert-ReplicationLegacyAllowed $replicationProjectRoot')
            for marker in ('repadmin /', 'New-Item', '| Out-File'):
                if marker in text:
                    self.assertLess(guard, text.index(marker))
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            fixture = Path(directory) / 'guard.ps1'
            fixture.write_text("$ErrorActionPreference='Stop'\n. '" + str(HELPER) + "'\n"
                               "function Test-ReplicationSqlSelected { return $true }\n"
                               "Assert-ReplicationLegacyAllowed 'SYNTHETIC'\n", encoding='utf-8-sig')
            result = self.run_ps(fixture)
            self.assertNotEqual(result.returncode, 0)

    def test_legacy_prepare_requires_neither_python_nor_database(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            fixture = Path(directory) / 'legacy.ps1'
            fixture.write_text("$ErrorActionPreference='Stop'\n. '" + str(HELPER) + "'\n"
                               "function Test-ReplicationSqlSelected { return $false }\n"
                               "function Invoke-ReplicationBridge { throw 'No Python' }\n"
                               "$p=Start-ReplicationPublication 'SYNTHETIC' 'local'\n"
                               "if ($p.Primary) { exit 1 }\n", encoding='utf-8-sig')
            self.assertEqual(self.run_ps(fixture).returncode, 0)


if __name__ == '__main__':
    unittest.main()
