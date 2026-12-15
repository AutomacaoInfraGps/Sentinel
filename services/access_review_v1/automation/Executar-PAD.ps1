[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Python,
    [Parameter(Mandatory = $true)]
    [guid]$ExecutionId,
    [ValidateSet('Manual', 'Mensal')]
    [string]$Origem = 'Manual'
)

$ErrorActionPreference = 'Stop'
if ($ExecutionId -eq [guid]::Empty) {
    throw 'ExecutionId deve identificar uma revisão válida.'
}
$pythonPath = (Resolve-Path -LiteralPath $Python -ErrorAction Stop).ProviderPath
if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf) -or
    [IO.Path]::GetFileName($pythonPath) -ine 'python.exe') {
    throw 'Informe o python.exe do ambiente do Sentinel.'
}
$projectPath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
if (-not (Test-Path -LiteralPath (Join-Path $projectPath 'services\access_review_v1\run_automate.py') -PathType Leaf)) {
    throw 'Instalação da Revisão de Acessos não encontrada.'
}
$moduleArguments = @('-B', '-m', 'services.access_review_v1.run_automate', '--execution-id', $ExecutionId.ToString())
if ($Origem -eq 'Mensal') {
    $moduleArguments = @('-B', '-m', 'services.access_review_v1.run_monthly', '--inside-pad', '--execution-id', $ExecutionId.ToString())
}
Push-Location -LiteralPath $projectPath
try {
    & $pythonPath @moduleArguments
    $resultCode = $LASTEXITCODE
}
finally {
    Pop-Location
}
exit $resultCode
