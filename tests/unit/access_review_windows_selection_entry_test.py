"""Exercita a entrada PowerShell real com coletor e montagem substituídos, sem rede."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
POWERSHELL = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'


@unittest.skipUnless(os.name == 'nt' and POWERSHELL.is_file(), 'Requer Windows PowerShell 5.1.')
class WindowsSelectionEntryTest(unittest.TestCase):
    def invoke(self, selected):
        with tempfile.TemporaryDirectory(prefix='selection-entry-') as temporary:
            root = Path(temporary)
            package = root / 'automation'
            (package / 'ad_v2').mkdir(parents=True)
            entry = package / 'Executar-AD-V2.ps1'
            shutil.copyfile(ROOT / 'services/access_review_v1/automation/Executar-AD-V2.ps1', entry)
            # Only these local stubs are dot-sourced by the real entry point.
            (package / 'ad_v2/Coletar-PilotoAD.ps1').write_text(r'''
param([string]$PastaSaida)
function Invoke-RegionalCollection(
    [string]$ServidorAD,[string]$PastaSaida,[bool]$Planejar=$false,
    [bool]$IncludeStandards=$false,[bool]$ExportReview=$false,
    [string]$ModoExecucao='Automatico',[string]$Saida='ambos',
    [bool]$SemInterface=$false,[bool]$FiltrarServidores=$false,
    [string[]]$ServidoresLocais=@()
) {
    [ordered]@{
        Filter=$FiltrarServidores
        Names=@($ServidoresLocais)
        Count=$ServidoresLocais.Count
        PowerShellMajor=$PSVersionTable.PSVersion.Major
        PowerShellMinor=$PSVersionTable.PSVersion.Minor
    } | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $env:SELECTION_TEST_RESULT -Encoding UTF8
    return (Join-Path $PastaSaida 'synthetic-collection')
}
''', encoding='utf-8-sig')
            python = root / 'fake-python.ps1'
            python.write_text('$global:LASTEXITCODE=0\n', encoding='utf-8-sig')
            driver = root / 'driver.ps1'
            driver.write_text(r'''
$ErrorActionPreference='Stop'
function Set-ReviewProgress { param($Stage,$Percent) }
& (Join-Path $PSScriptRoot 'automation/Executar-AD-V2.ps1') -SaidaAD evidencias
if($LASTEXITCODE -ne 0){exit $LASTEXITCODE}
''', encoding='utf-8-sig')
            environment = {key: value for key, value in os.environ.items()
                           if not key.startswith('SENTINEL_ACCESS_REVIEW_')}
            target = root / 'selection.json'
            environment.update(SENTINEL_ACCESS_REVIEW_HOME=str(root / 'instance'),
                               SENTINEL_ACCESS_REVIEW_PYTHON=str(python),
                               SELECTION_TEST_RESULT=str(target))
            if selected is not None:
                environment['SENTINEL_ACCESS_REVIEW_SERVERS'] = json.dumps(selected)
            result = subprocess.run([str(POWERSHELL), '-NoLogo', '-NoProfile', '-File', str(driver)],
                                    env=environment, capture_output=True, text=True,
                                    encoding='utf-8', errors='replace', timeout=20)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            captured = json.loads(target.read_text(encoding='utf-8-sig'))
            self.assertEqual((captured['PowerShellMajor'], captured['PowerShellMinor']), (5, 1))
            return captured

    def test_absent_selection_preserves_all_inventory_mode(self):
        result = self.invoke(None)
        self.assertFalse(result['Filter'])
        self.assertEqual(result['Names'], [])

    def test_empty_selection_stays_ad_only(self):
        result = self.invoke([])
        self.assertTrue(result['Filter'])
        self.assertEqual(result['Count'], 0)
        self.assertEqual(result['Names'], [])

    def test_single_selection_preserves_fqdn(self):
        names = ['srv-a.example.invalid']
        result = self.invoke(names)
        self.assertTrue(result['Filter'])
        self.assertEqual(result['Names'], names)
        self.assertEqual(result['Count'], 1)

    def test_multiple_selection_keeps_names_separate_at_typed_collector_boundary(self):
        names = ['srv-a', 'srv-b.example.invalid', 'srv-c']
        result = self.invoke(names)
        self.assertTrue(result['Filter'])
        self.assertEqual(result['Names'], names)
        self.assertEqual(result['Count'], len(names))


if __name__ == '__main__':
    unittest.main()
