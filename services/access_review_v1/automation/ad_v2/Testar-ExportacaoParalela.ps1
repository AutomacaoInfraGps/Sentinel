$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Coletar-PilotoAD.ps1')
function Assert($Condition,[string]$Message){if(-not $Condition){throw $Message}}
$temp=Join-Path ([IO.Path]::GetTempPath()) ('AD-PARALELO-TESTE-'+[guid]::NewGuid().ToString('N'))
$modules=Join-Path $temp 'ActiveDirectory'
$previousModules=$env:PSModulePath
$previousFailure=$env:SENTINEL_TEST_AD_FAILURE
$task=$null
try{
    $null=New-Item -ItemType Directory -Path $modules -Force
    # Modulo sintetico: nenhuma conexao de rede, RSAT ou credencial corporativa.
    @'
function Get-ADUser {
    [CmdletBinding()]param($SearchBase,$Filter,$Server,$Properties)
    if($Server -ne 'DC.TESTE.invalid'){throw 'DC_INCORRETO'}
    if($Filter -ne '*'){throw 'FILTRO_ALTEROU_ESCOPO_XLSX'}
    if($env:SENTINEL_TEST_AD_FAILURE -eq '1'){throw 'FALHA_SINTETICA'}
    Start-Sleep -Milliseconds 500
    foreach($name in @('Ativo','Desativado')){
        [pscustomobject]@{Name=$name;SamAccountName=$name;DistinguishedName=('CN='+$name+','+$SearchBase);
            Enabled=($name -eq 'Ativo');DisplayName=('Pessoa '+$name);EmailAddress='teste@example.invalid';
            Title='Teste';Department='TI';LastLogonDate=[datetime]'2026-11-12';whenCreated=[datetime]'2025-01-01';primaryGroupID=513}
    }
}
Export-ModuleMember -Function Get-ADUser
'@ | Set-Content -LiteralPath (Join-Path $modules 'ActiveDirectory.psm1') -Encoding UTF8
    $env:PSModulePath=$temp+[IO.Path]::PathSeparator+$previousModules
    $env:SENTINEL_TEST_AD_FAILURE='0'
    $ctx=New-PilotContext
    $ctx.DomainDN='DC=TESTE,DC=invalid';$ctx.DomainSID='S-1-5-21-1-2-3';$ctx.Server='DC.TESTE.invalid'
    $groupDN='CN=Domain Users,'+$ctx.DomainDN
    $ctx.Catalog[$groupDN]=[pscustomobject]@{Name='Domain Users';DistinguishedName=$groupDN;SID=[Security.Principal.SecurityIdentifier]::new($ctx.DomainSID+'-513');member=@();GroupCategory='Security'}
    $ctx.Users=@{'basico'=[pscustomobject]@{Enabled=$true}}
    $task=Start-ReviewUsersExport $ctx $temp
    Assert (-not $task.Worker.HasExited) 'Consulta bloqueou o inicio das evidencias'
    # Simula trabalho da captura enquanto a consulta detalhada ainda esta em andamento.
    $ctx.Users['basico'].Enabled=$false
    $result=Complete-ReviewUsersExport $task
    $task=$null
    Assert ($result.Exportacao.Registros.Count -eq 2) 'XLSX perdeu usuarios'
    Assert (@($result.Exportacao.Registros|Where-Object Ativo -eq $false).Count -eq 1) 'XLSX perdeu desativados'
    Assert ($result.Exportacao.Registros[0].Email -eq 'teste@example.invalid') 'Consulta detalhada perdeu campos'
    Assert ($result.Exportacao.Registros[0].Grupos[0].Nome -eq 'Domain Users') 'Serializacao perdeu SID ou vinculo de grupo primario'
    Assert ($ctx.Users.Count -eq 1 -and $ctx.Users.ContainsKey('basico')) 'Processo alterou usuarios das evidencias'
    Assert ($ctx.Issues.Count -eq 0 -and $result.Falhas.Count -eq 0) 'Consulta sintetica gerou falha'
    $env:SENTINEL_TEST_AD_FAILURE='1'
    $task=Start-ReviewUsersExport $ctx $temp
    $failed=$false
    try{$null=Complete-ReviewUsersExport $task}catch{$failed=$true}finally{$task=$null}
    Assert $failed 'Falha do processo foi tratada como sucesso'
    $env:SENTINEL_TEST_AD_FAILURE='0'
    $task=Start-ReviewUsersExport $ctx $temp
    $task.Worker.Kill()
    $cancelled=$false
    try{$null=Complete-ReviewUsersExport $task}catch{$cancelled=$true}finally{$task=$null}
    Assert $cancelled 'Processo interrompido foi tratado como sucesso'
    Assert (@(Get-ChildItem -LiteralPath $temp -Filter 'consulta-xlsx-*').Count -eq 0) 'Arquivos temporarios da consulta nao foram limpos'
    Write-Output 'Testes OK: consulta paralela em PowerShell separado, contexto isolado, dados completos, desativados e falha propagada. Sem AD/rede/capturas reais.'
}finally{
    if($null -ne $task){if(-not $task.Worker.HasExited){$task.Worker.Kill()};$task.Worker.Dispose()}
    $env:PSModulePath=$previousModules
    $env:SENTINEL_TEST_AD_FAILURE=$previousFailure
    $resolved=[IO.Path]::GetFullPath($temp)
    if($resolved.StartsWith([IO.Path]::GetFullPath([IO.Path]::GetTempPath()),[StringComparison]::OrdinalIgnoreCase) -and (Split-Path $resolved -Leaf) -like 'AD-PARALELO-TESTE-*'){
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
