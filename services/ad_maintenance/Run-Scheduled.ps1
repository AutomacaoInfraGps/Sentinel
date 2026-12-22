#Requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$ConfigPath,
    [Parameter(Mandatory)][string]$StatePath,
    [Parameter(Mandatory)][string]$PythonPath,
    [Parameter(Mandatory)][string]$EnvironmentPath,
    [ValidateSet('Daily','Computers','Monthly')][string]$Routine,
    [switch]$Apply
)
$ErrorActionPreference = 'Stop'
try {
    if ($Routine -ne 'Monthly') {
        & (Join-Path $PSScriptRoot 'Invoke-AdMaintenance.ps1') -ConfigPath $ConfigPath -StatePath $StatePath -Routine $Routine -Apply:$Apply -Confirm:$false
        if ($Routine -eq 'Daily') {
            & (Join-Path $PSScriptRoot 'Invoke-AdMaintenance.ps1') -ConfigPath $ConfigPath -StatePath $StatePath -Routine ComputerInactivity -Apply:$Apply -Confirm:$false
        }
    }
    $arguments = @((Join-Path $PSScriptRoot 'notify.py'), '--config', $ConfigPath, '--state', $StatePath, '--environment', $EnvironmentPath)
    if ($Routine -eq 'Monthly') { $arguments += '--monthly' }
    if ($Apply) { $arguments += '--send' }
    & $PythonPath @arguments
    if ($LASTEXITCODE -ne 0) { throw 'Notificacoes pendentes ou falha do dispatcher.' }
} catch { Write-Error 'Rotina AD falhou. Consultar diario privado e validar configuracao/conectividade.'; exit 1 }
