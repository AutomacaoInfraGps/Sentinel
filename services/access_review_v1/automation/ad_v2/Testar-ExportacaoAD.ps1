$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Coletar-PilotoAD.ps1')
function Assert($Condition,[string]$Message){if(-not $Condition){throw $Message}}
$ctx=New-PilotContext;$ctx.DomainDN='DC=TESTE,DC=invalid';$ctx.DomainSID='S-1-5-21-1-2-3';$ctx.Server='DC.TESTE.invalid';$ctx.Users=@{}
$names=@('Manter','ExcluirDireto','ExcluirAninhado','ExcluirPrimario','Desativado')
foreach($name in $names){$u=[pscustomobject]@{Name=$name;SamAccountName=$name;DistinguishedName=('CN='+$name+','+$ctx.DomainDN);Enabled=($name -ne 'Desativado');DisplayName=('Pessoa '+$name);EmailAddress='pessoa@example.invalid';Title='Exemplo';Department='TI';LastLogonDate=[datetime]'2026-10-30';whenCreated=[datetime]'2025-01-01'};$ctx.Users[$u.DistinguishedName]=$u}
$script:exportContext=$ctx
$group=[pscustomobject]@{Name='GGS_Suporte_Instalacao_Dominio';SamAccountName='GGS_Suporte_Instalacao_Dominio';DistinguishedName=('CN=Excluir,'+$ctx.DomainDN);SID=[pscustomobject]@{Value=($ctx.DomainSID+'-1100')}}
$nested=[pscustomobject]@{Name='GrupoAninhado';DistinguishedName=('CN=Aninhado,'+$ctx.DomainDN);SID=[pscustomobject]@{Value=($ctx.DomainSID+'-1101')}}
$ctx.Catalog[$group.DistinguishedName]=$group;$ctx.Catalog[$nested.DistinguishedName]=$nested
function Get-ADGroupMember{[CmdletBinding()]param($Identity,$Server)
    $name=if($Identity -like 'CN=Excluir,*'){'ExcluirDireto'}else{'ExcluirAninhado'}
    $u=$script:exportContext.Users['CN='+$name+','+$script:exportContext.DomainDN]
    [pscustomobject]@{Name=$u.Name;SamAccountName=$u.SamAccountName;ObjectClass='user';DistinguishedName=$u.DistinguishedName}
    if($Identity -like 'CN=Excluir,*'){[pscustomobject]@{Name='GrupoAninhado';SamAccountName='GrupoAninhado';ObjectClass='group';DistinguishedName=('CN=Aninhado,'+$script:exportContext.DomainDN)}}
}
function Get-ADObject{[CmdletBinding()]param($LDAPFilter,$SearchBase,$Server,$Properties)
    if($LDAPFilter -like '*primaryGroupID=1101*'){
        $u=$script:exportContext.Users['CN=ExcluirPrimario,'+$script:exportContext.DomainDN]
        [pscustomobject]@{Name=$u.Name;sAMAccountName=$u.SamAccountName;ObjectClass='user';DistinguishedName=$u.DistinguishedName}
    }
}
$kept=$ctx.Users['CN=Manter,'+$ctx.DomainDN]
$kept|Add-Member -NotePropertyName primaryGroupID -NotePropertyValue 513
$supportDN='CN=Suporte,'+$ctx.DomainDN;$adminDN='CN=Admins,'+$ctx.DomainDN
foreach($spec in @(
    @{Name='Domain Users';DN=('CN=Domain Users,'+$ctx.DomainDN);SID=($ctx.DomainSID+'-513');Members=@()},
    @{Name='GGS_Suporte_Exemplo';DN=$supportDN;SID=($ctx.DomainSID+'-1102');Members=@($kept.DistinguishedName,$adminDN)},
    @{Name='Administrators';DN=$adminDN;SID='S-1-5-32-544';Members=@($supportDN)}
)){
    $ctx.Catalog[$spec.DN]=[pscustomobject]@{Name=$spec.Name;DistinguishedName=$spec.DN;SID=[pscustomobject]@{Value=$spec.SID};member=$spec.Members}
}
$result=Get-ReviewUsers $ctx
Assert ($result.Registros.Count -eq 2 -and 'Manter' -in $result.Registros.Login -and 'Desativado' -in $result.Registros.Login) 'Ativos e desativados nao foram incluidos com exclusao direta/aninhada/primaria'
Assert ($result.Resumo.UsuariosAtivos -eq 4 -and $result.Resumo.UsuariosDesativados -eq 1 -and $result.Resumo.UsuariosExcluidos -eq 3 -and $result.Resumo.UsuariosExportados -eq 2) 'Contagens de usuarios divergentes'
$keptRecord=@($result.Registros|Where-Object Login -eq 'Manter')[0]
$disabledRecord=@($result.Registros|Where-Object Login -eq 'Desativado')[0]
Assert ($keptRecord.Ativo -eq $true -and $disabledRecord.Ativo -eq $false) 'Estado Enabled real nao preservado'
Assert ($keptRecord.Email -eq 'pessoa@example.invalid' -and $keptRecord.Departamento -eq 'TI' -and $keptRecord.Nome -eq 'Pessoa Manter') 'Campos de exportacao perdidos'
Assert ($keptRecord.Grupos.Count -eq 3) 'Grupos diretos, aninhados e primario perdidos ou duplicados no ciclo'
Assert ('S-1-5-32-544' -in $keptRecord.Grupos.SID) 'Grupo administrativo aninhado ausente'
$direct=$ctx.Users['CN=ExcluirDireto,'+$ctx.DomainDN]
$ctx.Catalog[$supportDN].member+=@($direct.DistinguishedName)
$exceptionResult=Get-ReviewUsers $ctx
Assert ($exceptionResult.Registros.Count -eq 3 -and 'ExcluirDireto' -in $exceptionResult.Registros.Login) 'Usuario de outro suporte foi excluido por tambem pertencer a Instalacao_Dominio'
Assert ($exceptionResult.Resumo.UsuariosExcluidos -eq 2 -and $exceptionResult.Resumo.UsuariosMantidosPorOutroSuporte -eq 1) 'Contagens da excecao de suporte incorretas'
Assert ('ExcluirAninhado' -notin $exceptionResult.Registros.Login -and 'ExcluirPrimario' -notin $exceptionResult.Registros.Login) 'Usuarios somente de Instalacao_Dominio nao foram excluidos'
# Um usuario comum sem suporte continua elegivel; associacao aninhada a outro suporte tambem preserva o usuario.
$ctx.Catalog[$supportDN].member=@($adminDN)
$ctx.Catalog[$adminDN].member=@($kept.DistinguishedName,$direct.DistinguishedName)
$nestedException=Get-ReviewUsers $ctx
Assert ('ExcluirDireto' -in $nestedException.Registros.Login) 'Outro suporte por associacao aninhada foi ignorado'
$ctx.Catalog[$supportDN].member=@()
$ctx.Catalog[$adminDN].member=@()
$ordinary=Get-ReviewUsers $ctx
Assert ($ordinary.Registros.Count -eq 2 -and 'Manter' -in $ordinary.Registros.Login -and 'Desativado' -in $ordinary.Registros.Login) 'Usuario comum ativo ou desativado sem GGS_Suporte foi removido'
$manual=Get-ReviewAuthorship 'TESTE\pessoa' 'Automatico' ''
Assert ($manual.Modo -eq 'Manual' -and $manual.Responsavel -ceq 'TESTE\pessoa') 'Autor manual substituido'
$monthly=Get-ReviewAuthorship 'TESTE\bot.exemplo' 'Automatico' 'TESTE\bot.exemplo'
Assert ($monthly.Modo -eq 'Mensal' -and $monthly.Responsavel -ceq 'Sentinel' -and $null -eq $monthly.Solicitante) 'Autor mensal incorreto'
$otherDomain=Get-ReviewAuthorship 'OUTRO\bot.exemplo' 'Automatico' 'TESTE\bot.exemplo'
Assert ($otherDomain.Modo -eq 'Manual' -and $otherDomain.Responsavel -ceq 'OUTRO\bot.exemplo') 'Nome igual em outro dominio assumiu autoria do bot'
$nullConfig=Get-ReviewAuthorship 'TESTE\pessoa' 'Automatico' $null
Assert ($nullConfig.Modo -eq 'Manual') 'Conta nao configurada alterou autoria manual'
$caseInsensitive=Get-ReviewAuthorship 'teste\BOT.EXEMPLO' 'Mensal' 'TESTE\bot.exemplo'
Assert ($caseInsensitive.Modo -eq 'Mensal' -and $caseInsensitive.IdentidadeReal -ceq 'teste\BOT.EXEMPLO') 'Comparacao alterou identidade real'
$requested=Get-ReviewAuthorship 'TESTE\bot.exemplo' 'Automatico' 'TESTE\bot.exemplo' 'TESTE\solicitante' 'manual'
Assert ($requested.Modo -eq 'Manual' -and $requested.Responsavel -eq 'TESTE\solicitante' -and $requested.IdentidadeReal -eq 'TESTE\bot.exemplo') 'Solicitante confundido com executor'
try{Get-ReviewAuthorship 'TESTE\bot.exemplo' 'Automatico' 'TESTE\bot.exemplo' '' 'manual';throw 'ACEITOU_MANUAL_SEM_SOLICITANTE'}catch{Assert ($_.Exception.Message -eq 'SOLICITANTE_NAO_IDENTIFICADO') 'Conta tecnica exposta como autor manual'}
try{Get-ReviewAuthorship 'TESTE\pessoa' 'Mensal' 'TESTE\bot.exemplo';throw 'ACEITOU_AUTORIA_FALSA'}catch{Assert ($_.Exception.Message -eq 'EXECUCAO_MENSAL_REQUER_CONTA_BOT_CONFIGURADA') 'Modo mensal aceitou outra identidade'}
try{Get-ReviewAuthorship 'TESTE\bot.exemplo' 'Mensal' '';throw 'ACEITOU_BOT_NAO_CONFIGURADO'}catch{Assert ($_.Exception.Message -eq 'CONTA_BOT_NAO_CONFIGURADA') 'Modo mensal aceitou conta nao configurada'}
try{Get-ReviewAuthorship 'TESTE\bot.exemplo' 'Automatico' 'bot.exemplo';throw 'ACEITOU_CONFIG_INVALIDA'}catch{Assert ($_.Exception.Message -eq 'CONTA_BOT_CONFIGURADA_INVALIDA') 'Conta sem dominio foi aceita'}
function Get-ADComputer{[CmdletBinding()]param($SearchBase,$Filter,$Properties,$Server)
    foreach($spec in @(@('DC01','Windows Server 2022',516,8192),@('RODC01','Windows Server 2022',521,8192),@('ABC-A1B2C3','Windows Server 2022',515,4096),@('ABC-Z9Y8X7','Windows 11',515,4096),@('SemSistema','',515,4096),@('ABC-Q1W2E3','',515,4096))){
        [pscustomobject]@{Name=$spec[0];OperatingSystem=$spec[1];primaryGroupID=$spec[2];userAccountControl=$spec[3];DNSHostName=($spec[0]+'.TESTE.invalid');Enabled=$true;DistinguishedName=('CN='+$spec[0]+','+$SearchBase)}
    }
}
$servers=@(Get-ReviewServers $ctx)
Assert ($servers.Count -eq 4) 'Inventario incluiu estacoes ou perdeu servidores'
Assert (@($servers|Where-Object Papel -eq 'DC').Count -eq 1 -and @($servers|Where-Object Papel -eq 'RODC').Count -eq 1) 'DC/RODC nao diferenciados'
Assert (@($servers|Where-Object Papel -eq 'CANDIDATO_NAO_CONFIRMADO').Count -eq 1) 'Nome fora do padrao foi tratado como servidor confirmado'
Assert (@($servers|Where-Object ColetaLocal -ne 'NAO_EXECUTADA_NESTE_PACOTE').Count -eq 0) 'Inventario alegou coleta local'
Write-Output 'Testes OK: ativos e desativados com nome e Enabled real; somente Instalacao_Dominio excluido; outro suporte e usuario comum preservados; autoria e inventario. Sem AD/rede/GUI.'
