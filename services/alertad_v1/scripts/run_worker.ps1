param(
    [Parameter(Mandatory = $true)]
    [string]$Database,

    [Parameter(Mandatory = $true)]
    [string]$Settings,

    [string]$EnvironmentFile,
    [string]$SentinelEnvironmentFile,
    [string]$AccountScope,
    [switch]$MonitorPasswordExpiry,
    [switch]$EnablePasswordExpiryDelivery,

    [string]$LogFile = "logs\alertad.jsonl",
    [switch]$DryRun,
    [switch]$Once,
    [switch]$InitializeAtEnd,
    [switch]$SentinelSql
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"
$launcher = Join-Path $projectRoot "alertad.py"
$sentinelRoot = Split-Path -Parent (Split-Path -Parent $projectRoot)
$selectedSql = $false
if ($sentinelRoot -ieq 'C:\Automacao') {
    $selectedSql = (Test-Path -LiteralPath (Join-Path $sentinelRoot 'instance\alertad-v1-storage.json')) -or
                   (Test-Path -LiteralPath (Join-Path $sentinelRoot 'instance\alertad-v1-sql-only.json'))
}
if ($SentinelSql -or $selectedSql) {
    if ($sentinelRoot -ine 'C:\Automacao' -or $DryRun -or $InitializeAtEnd) {
        throw 'Contexto SQL do Sentinel divergente.'
    }
    $python = Join-Path $sentinelRoot '.venv31410\Scripts\python.exe'
    $launcher = Join-Path $sentinelRoot 'scripts\run_alertad_v1_sql.py'
}

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Python do ambiente virtual não encontrado: $python"
}

$workerArguments = @(
    $launcher,
    "worker",
    $Database,
    "--settings", $Settings,
    "--log-file", $LogFile
)

if ($EnvironmentFile) {
    $workerArguments += @("--env-file", $EnvironmentFile)
}

if ($SentinelEnvironmentFile) {
    $workerArguments += @("--sentinel-environment", $SentinelEnvironmentFile)
}
if ($AccountScope) { $workerArguments += @('--account-scope', $AccountScope) }
if ($MonitorPasswordExpiry) { $workerArguments += '--password-expiry' }
if ($EnablePasswordExpiryDelivery) { $workerArguments += '--password-expiry-deliveries' }

if ($DryRun) { $workerArguments += "--dry-run" }
if ($Once) { $workerArguments += "--once" }
if ($InitializeAtEnd) { $workerArguments += "--initialize-at-end" }

& $python @workerArguments
exit $LASTEXITCODE
