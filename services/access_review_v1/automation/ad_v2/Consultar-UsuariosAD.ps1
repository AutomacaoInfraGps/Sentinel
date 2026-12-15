[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$Entrada,[Parameter(Mandatory=$true)][string]$Saida)
$ErrorActionPreference='Stop'
try{
    $Host.UI.RawUI.WindowTitle='Revisao AD - consulta XLSX'
    Write-Host 'Consultando todos os usuarios para o XLSX. Nao utiliza a area de trabalho.'
    . (Join-Path $PSScriptRoot 'Coletar-PilotoAD.ps1')
    Import-Module ActiveDirectory -ErrorAction Stop
    $snapshot=Import-Clixml -LiteralPath $Entrada
    $context=New-PilotContext
    foreach($key in @('DomainDN','DomainSID','Server','Catalog')){$context[$key]=$snapshot[$key]}
    Get-DetailedReviewUsers $context|Export-Clixml -LiteralPath ($Saida+'.tmp') -Depth 18 -Encoding UTF8
    Move-Item -LiteralPath ($Saida+'.tmp') -Destination $Saida
    exit 0
}catch{
    Write-Host 'Consulta do XLSX falhou. A coleta principal registrara a pendencia.' -ForegroundColor Red
    exit 1
}
