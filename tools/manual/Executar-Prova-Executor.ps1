[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Python,
    [Parameter(Mandatory)][guid]$ExecutionId
)

$ErrorActionPreference = 'Stop'
if ((Split-Path -Leaf $PSScriptRoot) -ne 'Sentinel-Prova-Executor-PAD' -or
    -not (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'PROVA-EXECUTOR.txt') -PathType Leaf)) {
    throw 'Execute na pasta extraida Sentinel-Prova-Executor-PAD.'
}
if ((Get-Item -LiteralPath $PSScriptRoot).Attributes -band [IO.FileAttributes]::ReparsePoint) {
    throw 'Pasta de prova redirecionada.'
}
Push-Location -LiteralPath $PSScriptRoot
try {
    & $Python -I -B (Join-Path $PSScriptRoot 'Conferir-Prova-Executor.py') validar $ExecutionId.ToString()
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    & (Join-Path $PSScriptRoot 'services/access_review_v1/automation/Executar-PAD.ps1') `
        -Python $Python -ExecutionId $ExecutionId -Origem Mensal
    $executorCode = $LASTEXITCODE
    & $Python -I -B (Join-Path $PSScriptRoot 'Conferir-Prova-Executor.py') resultado $ExecutionId.ToString() $executorCode
    exit $LASTEXITCODE
} finally { Pop-Location }
