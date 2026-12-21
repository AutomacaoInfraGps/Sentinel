[CmdletBinding()]
param([string]$PythonPath)

$ErrorActionPreference = 'Stop'
if ($env:COMPUTERNAME -ine 'RIGEL') { throw 'Execute o pacote no Rigel.' }

$collector = Join-Path $PSScriptRoot 'scripts\replicacao\collect_ad_health.py'
if (-not (Test-Path -LiteralPath $collector -PathType Leaf)) {
    throw 'Extraia o pacote completo e execute o script na pasta extraída.'
}

if (-not $PythonPath) {
    $PythonPath = @(
        'C:\Automacao\.venv31410\Scripts\python.exe',
        'C:\Automacao\.venv\Scripts\python.exe',
        'C:\Automacao\venv\Scripts\python.exe'
    ) | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
}
if (-not $PythonPath -or -not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) {
    throw 'Informe o executável do Python do Sentinel no parâmetro -PythonPath.'
}
$PythonPath = (Resolve-Path -LiteralPath $PythonPath).Path

Push-Location -LiteralPath $PSScriptRoot
try {
    $startedAt = [DateTimeOffset]::UtcNow
    & $PythonPath -B -m scripts.replicacao.collect_ad_health --domain galaxia.local --include-diagnostics --deadline-seconds 1800
    $code = $LASTEXITCODE

    $source = Join-Path $PSScriptRoot 'instance\replication-ad\report.json'
    if ($code -notin (0, 1) -or -not (Test-Path -LiteralPath $source -PathType Leaf)) {
        throw "O coletor encerrou com código $code sem publicar um relatório desta execução."
    }

    $report = Get-Content -LiteralPath $source -Encoding UTF8 -Raw | ConvertFrom-Json
    if ($report.version -ne 1 -or [DateTimeOffset]::Parse($report.attempt.started_at) -lt $startedAt -or
        $report.attempt.state -notin ('completed', 'partial', 'failed')) {
        throw 'O relatório disponível não corresponde à execução que acabou de rodar.'
    }

    $destination = Join-Path $PSScriptRoot ('replicacao-ad-{0}.json' -f (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
    Copy-Item -LiteralPath $source -Destination $destination
    Write-Host "JSON salvo em $destination"
    Write-Host "Estado da coleta: $($report.attempt.state)"
    exit $code
}
finally {
    Pop-Location
}
