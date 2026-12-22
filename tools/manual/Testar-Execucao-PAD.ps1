[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Python,
    [guid]$ExecutionId = [guid]::NewGuid(),
    [string]$PastaResultados
)

$ErrorActionPreference = 'Stop'
if (-not $PastaResultados) {
    $PastaResultados = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Sentinel\prova-pad'
}
$resultDir = [IO.Path]::GetFullPath($PastaResultados)
$null = New-Item -ItemType Directory -Force -Path $resultDir
$reportPath = Join-Path $resultDir "$ExecutionId.json"
$report = [ordered]@{
    execution_id = $ExecutionId.ToString()
    powershell = $PSVersionTable.PSVersion.ToString()
    session_id = [Diagnostics.Process]::GetCurrentProcess().SessionId
    code = 'PYTHON_START_FAILED'
    python_exit_code = $null
    result = $null
}

function Write-ProbeReport {
    $report | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $reportPath -Encoding UTF8
}

Write-ProbeReport
Write-Host "Relatorio: $reportPath"
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    $report.code = 'PYTHON_NOT_FOUND'
    Write-ProbeReport
    exit 1
}

$probe = @'
import json
import sqlite3
import sys
import tempfile
from importlib import import_module
from pathlib import Path


def dependencies():
    return {name: available(name) for name in (
        'filelock', 'psutil', 'lxml.etree', 'PIL.Image', 'playwright.sync_api', 'openpyxl'
    )}


def available(name):
    try:
        import_module(name)
    except Exception:
        return False
    return True


def check_storage(directory):
    from contextlib import closing

    with closing(sqlite3.connect(directory / 'teste.sqlite3')) as db:
        with db:
            db.execute('CREATE TABLE sample (result TEXT NOT NULL)')
            db.execute('INSERT INTO sample VALUES (?)', ('sentinel-pad',))
        return db.execute('SELECT result FROM sample').fetchone() == ('sentinel-pad',)


def check_browser(directory, result):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='msedge', headless=False, timeout=12000)
        try:
            result['edge_opened'] = True
            page = browser.new_page()
            page.set_default_timeout(6000)
            page.set_content('<title>Sentinel - Prova PAD</title><table><tbody>'
                             '<tr><td>usuario-ficticio</td></tr></tbody></table>')
            result['page_read'] = page.locator('tbody td').inner_text() == 'usuario-ficticio'
            image = directory / 'pagina.png'
            page.screenshot(path=image, timeout=6000)
            with image.open('rb') as stream:
                result['png_saved'] = stream.read(8) == b'\x89PNG\r\n\x1a\n'
        finally:
            browser.close()


def main():
    result = dict(version=sys.version.split()[0], dependencies=dependencies(), storage=False,
                  edge_opened=False, page_read=False, png_saved=False, errors={})
    try:
        with tempfile.TemporaryDirectory(dir=sys.argv[1], prefix='execucao-') as temp:
            directory = Path(temp)
            try:
                result['storage'] = check_storage(directory)
            except Exception as exc:
                result['errors']['storage'] = type(exc).__name__
            if result['dependencies']['playwright.sync_api']:
                try:
                    check_browser(directory, result)
                except Exception as exc:
                    result['errors']['browser'] = type(exc).__name__
    except Exception as exc:
        result['errors']['workspace'] = type(exc).__name__
    print(json.dumps(result, separators=(',', ':')))
    return 0 if all((all(result['dependencies'].values()), result['storage'],
                     result['edge_opened'], result['page_read'], result['png_saved'],
                     not result['errors'])) else 1


raise SystemExit(main())
'@

try {
    $output = $probe | & $Python -I -B - $resultDir 2>$null
    $report.python_exit_code = $LASTEXITCODE
    if ($output) {
        $report.result = ($output -join "`n") | ConvertFrom-Json
        $report.code = if ($report.python_exit_code -eq 0) { 'PROBE_OK' } else { 'PROBE_FAILED' }
    }
} catch {
    $report.code = 'PYTHON_RESULT_UNAVAILABLE'
}

Write-ProbeReport
Write-Host $report.code
if ($report.code -ne 'PROBE_OK') { exit 1 }
exit 0
