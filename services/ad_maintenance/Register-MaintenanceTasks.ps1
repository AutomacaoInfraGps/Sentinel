#Requires -Version 5.1
[CmdletBinding(SupportsShouldProcess, ConfirmImpact='High')]
param(
    [Parameter(Mandatory)][string]$ConfigPath,
    [Parameter(Mandatory)][string]$StatePath,
    [Parameter(Mandatory)][string]$PythonPath,
    [Parameter(Mandatory)][string]$EnvironmentPath,
    [Parameter(Mandatory)][string]$ServiceAccount,
    [switch]$Apply
)
$ErrorActionPreference = 'Stop'
if ($ServiceAccount -notmatch '^[^\\]+\\[^\\]+\$$') { throw 'Informe uma gMSA no formato DOMINIO\conta$.' }
$config = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($path in @($ConfigPath,$StatePath,$PythonPath,$EnvironmentPath)) {
    if (-not [IO.Path]::IsPathRooted($path) -or -not (Test-Path -LiteralPath $path) -or $path.Contains('"')) { throw 'Caminho absoluto invalido.' }
}
$principal = New-ScheduledTaskPrincipal -UserId $ServiceAccount -LogonType Password -RunLevel Limited
# gMSA: Task Scheduler manages the password, no password stored in source or arguments.
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 6)
foreach ($routine in @('Daily','Computers','Monthly')) {
    $time = if ($routine -eq 'Computers') { '12:30' } elseif ($routine -eq 'Daily') { $config.DailyTime } else { $config.MonthlyTime }
    if ($time -notmatch '^([01][0-9]|2[0-3]):[0-5][0-9]$') { throw 'Horario invalido.' }
    $runner = Join-Path $PSScriptRoot 'Run-Scheduled.ps1'
    $args = '-NoProfile -NonInteractive -File "{0}" -ConfigPath "{1}" -StatePath "{2}" -PythonPath "{3}" -EnvironmentPath "{4}" -Routine {5}' -f $runner,$ConfigPath,$StatePath,$PythonPath,$EnvironmentPath,$routine
    if ($Apply) { $args += ' -Apply' }
    $action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -Argument $args -WorkingDirectory $PSScriptRoot
    $trigger = New-ScheduledTaskTrigger -Daily -At $time
    if ($PSCmdlet.ShouldProcess("Sentinel-AD-$routine", 'Registrar tarefa para gMSA')) {
        Register-ScheduledTask -TaskName "Sentinel-AD-$routine" -Action $action -Trigger $trigger -Principal $principal -Settings $settings -ErrorAction Stop | Out-Null
    }
}
