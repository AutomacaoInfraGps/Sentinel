[CmdletBinding()]
param(
    [string]$Python = 'C:\AlertAD-Test\app\.venv\Scripts\python.exe',
    [string]$AccountScope = 'C:\AlertAD-Test\contas-escopo\contas-escopo.json'
)

$ErrorActionPreference = 'Stop'
$runnerV2 = Join-Path $PSScriptRoot 'run_hml.py'
$logsV2 = 'C:\AlertAD-Test\logs\v2'

try {
    foreach ($fileV2 in @($Python, $runnerV2, $AccountScope)) {
        if (-not (Test-Path -LiteralPath $fileV2 -PathType Leaf)) {
            throw 'Required HML file missing; verify Python, V2 code and account scope.'
        }
    }
    [System.IO.Directory]::CreateDirectory($logsV2) | Out-Null
    $runV2 = [DateTime]::UtcNow.ToString('yyyyMMdd-HHmmss') + '-' + [Guid]::NewGuid().ToString('N').Substring(0,8)
    $stdoutV2 = Join-Path $logsV2 ($runV2 + '-stdout.jsonl')
    $stderrV2 = Join-Path $logsV2 ($runV2 + '-stderr.txt')
    # Invoke directly: the scheduled action remains attached to Python.
    # Separate redirection also avoids PowerShell 5 NativeCommandError wrapping.
    $ErrorActionPreference = 'Continue'
    try {
        & $Python -B -u $runnerV2 --profile integrated --continuous --scope $AccountScope --directory-all --recover-history 1> $stdoutV2 2> $stderrV2
        $resultV2 = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = 'Stop' }
    if ($null -eq $resultV2) { exit 1 }
    exit $resultV2
}
catch {
    Write-Output 'HML V2 launcher failed. Verify files, permissions and the V2 logs. No external delivery is enabled.'
    exit 1
}
