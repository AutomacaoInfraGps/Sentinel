$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
$root=Split-Path $PSScriptRoot
Import-Module (Join-Path $root 'AdMaintenance.psm1') -Force
Import-Module (Join-Path $root 'v2/RegionalBaseline.psm1') -Force
$script:checks=0
function Assert($Condition,[string]$Message) { if (-not $Condition) { throw $Message }; $script:checks++ }
function LocalFileTime([datetime]$Date) { [datetime]::SpecifyKind($Date,[DateTimeKind]::Local).ToFileTimeUtc() }
$now=[datetime]'2026-12-17T23:59:00'
Assert ((Get-InactivityDays (LocalFileTime '2026-09-18T23:59:59') $now) -eq 90) '90 dias de calendario'
Assert ((Get-InactivityDays (LocalFileTime '2026-09-19T00:00:01') $now) -eq 89) '89 dias'
Assert ($null -eq (Get-InactivityDays 0 $now)) 'timestamp ausente'
Assert ($null -eq (Get-InactivityDays (LocalFileTime '2026-12-18') $now)) 'timestamp futuro'
Assert (Test-PagerValid '1234 5678') 'valor preenchido e aceito independentemente do tamanho'
Assert (Test-PagerValid "12 345`t6789") 'valor preenchido com espacos e aceito'
Assert (Test-PagerValid "12 345`t67890") 'dez digitos com espacos validos'
Assert (Test-PagerValid '12345678901') 'onze digitos preenchidos sao aceitos'
Assert (Test-PagerValid '12345ABCDE') 'dez caracteres com letras validos'
Assert (Test-PagerValid '543D003710') 'exemplo anonimizado do usuario e valido'
Assert (Test-PagerValid '543D  003710') 'exemplo com espacos continua valido'
Assert (Test-PagerValid 'ABCDEFGHIJ') 'regra valida contagem sem restringir formato'
Assert (Test-PagerValid '1234-56789') 'outros caracteres contam sem restricao numerica'
Assert (Test-PagerValid '543D00371') 'nove caracteres preenchidos sao aceitos'
Assert (Test-PagerValid '543D0037100') 'onze caracteres preenchidos sao aceitos'
Assert (-not (Test-PagerValid '    ')) 'apenas espacos nao preenche o Pager'
$unchangedPager='543D  003710'; $null=Test-PagerValid $unchangedPager
Assert ($unchangedPager -ceq '543D  003710') 'validacao preserva conteudo original com espacos'
Assert (Test-PagerValid '12345-67890') 'valor preenchido com pontuacao e aceito'
Assert (-not (Test-PagerValid '')) 'Pager vazio gera pendencia'
Assert (-not (Test-PagerValid " `t`r`n")) 'Pager com apenas espacos tabulacoes e quebras gera pendencia'
Assert (Test-PagerValid '0012345678') 'zeros iniciais preservados na validacao'
Assert (-not (Test-PagerValid $null)) 'pager nulo'
Assert ((Get-DnParent 'CN=Support\, Regional,OU=EST,DC=example,DC=invalid') -eq 'OU=EST,DC=example,DC=invalid') 'DN escapado'
$temp=Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
$null=New-Item -ItemType Directory -Path $temp
$previousModulePath=$env:PSModulePath
try {
    $fake=Join-Path $temp 'ActiveDirectory'
    $null=New-Item -ItemType Directory -Path $fake
    @'
function Get-ADRootDSE { param($Server) [pscustomobject]@{defaultNamingContext='DC=example,DC=invalid'} }
function Get-ADForest { [pscustomobject]@{Domains=@('example.invalid')} }
function Get-ADDomainController { param([switch]$Discover,$DomainName,[switch]$Writable) [pscustomobject]@{HostName='dc.example.invalid'} }
function Get-ADGroup {
    param($LDAPFilter,$Properties,$Server,$SearchBase,$SearchScope)
    $global:LastGroupFilter=$LDAPFilter; $global:LastGroupBase=$SearchBase
    foreach ($group in $global:AdGroupFixtures) {
        if (-not $group.PSObject.Properties['SID']) {
            $rid=1+[Math]::Abs([long]$group.ObjectGUID.GetHashCode())
            $group | Add-Member -NotePropertyName SID -NotePropertyValue ('S-1-5-21-1000-2000-3000-'+$rid)
        }
        $group
    }
}
function Get-ADOrganizationalUnit { param($Filter,$Server) $global:AdOuFixtures }
function Get-ADObject {
    param($Identity,$Properties,$LDAPFilter,$SearchBase,$SearchScope,$Server)
    if ($global:FailRegionalRoot) { throw 'Synthetic regional lookup failure' }
    if ($Identity) {
        if ($global:FailAcl) { throw 'Synthetic ACL lookup failure' }
        $global:AclReads++
        $rules=@()
        if ($global:AclByDN.ContainsKey($Identity)) { $rules=@($global:AclByDN[$Identity]) }
        else {
            foreach ($group in $global:AdGroupFixtures) {
                if ($group.DistinguishedName.EndsWith(','+$Identity,[StringComparison]::OrdinalIgnoreCase)) {
                    $rules += [pscustomobject]@{IdentityReference=[string]$group.SID; ActiveDirectoryRights=32; AccessControlType='Allow'; IsInherited=$false}
                }
            }
        }
        $descriptor=[pscustomobject]@{Rules=$rules}
        $descriptor | Add-Member -MemberType ScriptMethod -Name GetAccessRules -Value {
            param($IncludeExplicit,$IncludeInherited,$IdentityType)
            $global:AclIncludedInherited=$IncludeInherited
            $this.Rules
        }
        return [pscustomobject]@{DistinguishedName=$Identity; nTSecurityDescriptor=$descriptor}
    }
    if ($SearchScope -eq 'OneLevel') {
        if ($SearchBase -eq 'DC=example,DC=invalid') { return $global:RegionalRoots }
        return @($global:ComputerFolders | Where-Object { ($_.DistinguishedName -split ',',2)[1] -eq $SearchBase })
    }
    return $global:ComputerFolders
}
function Get-ADGroupMember {
    param($Identity,[switch]$Recursive,$Server)
    if ($global:MembersByGroup.ContainsKey([string]$Identity)) {
        if ($global:MembersByGroup[[string]$Identity] -eq 'Fail') { throw 'Synthetic membership failure' }
        return $global:MembersByGroup[[string]$Identity]
    }
    $global:GroupMembers
}
function Get-ADUser {
    param($Identity,$Server,$Properties,$SearchBase,$SearchScope,$Filter)
    if ($Identity) { $global:IdentityReads++; return $global:AdUserFixtures[0] }
    $global:UserQueries++; $global:AdUserFixtures
}
function Get-ADComputer {
    param($Identity,$Server,$Properties,$SearchBase,$SearchScope,$Filter)
    if ($Identity) {
        if ($global:FreshOverrides.ContainsKey([string]$Identity)) { return $global:FreshOverrides[[string]$Identity] }
        return @($global:AdComputerFixtures | Where-Object ObjectGUID -eq $Identity)[0]
    }
    if ($SearchBase -eq 'OU=Computadores,OU=Regionais,DC=example,DC=invalid') {
        if ($SearchScope -ne 'OneLevel') { throw 'Expected OneLevel' }
        $global:ContainerQueries++
        if ($global:FailContainer) { throw 'Synthetic directory failure' }
        return @($global:AdComputerFixtures | Where-Object { ($_.DistinguishedName -split ',',2)[1] -eq $SearchBase })
    }
    if ($global:RejectWideQueries) { throw 'Unexpected full domain computer scan' }
    $global:WideQueries++; $global:AdComputerFixtures
}
function Set-ADUser {
    param($Identity,$Server,$Replace)
    if ($global:FailWrite) { throw 'Synthetic uncertain write' }
    $global:Writes++; $global:AdUserFixtures[0].info=$Replace.info
    $global:AdUserFixtures[0].userAccountControl=$Replace.userAccountControl; $global:AdUserFixtures[0].Enabled=$false
}
function Remove-ADComputer {
    [CmdletBinding(SupportsShouldProcess)]param($Identity,$Server)
    $global:Deletes++; $global:AdComputerFixtures=@($global:AdComputerFixtures | Where-Object ObjectGUID -ne $Identity)
}
Export-ModuleMember -Function *
'@ | Set-Content (Join-Path $fake 'ActiveDirectory.psm1') -Encoding UTF8
    $env:PSModulePath=$temp+';'+$env:PSModulePath
    Remove-Module ActiveDirectory -ErrorAction SilentlyContinue
    $global:Writes=0; $global:Deletes=0; $global:IdentityReads=0
    $global:UserQueries=0; $global:ContainerQueries=0; $global:WideQueries=0
    $global:FailWrite=$false; $global:FailContainer=$false; $global:RejectWideQueries=$false
    $global:FreshOverrides=@{}
    $global:MembersByGroup=@{}
    $global:AclByDN=@{}; $global:FailAcl=$false; $global:AclReads=0; $global:AclIncludedInherited=$false
    $global:FailRegionalRoot=$false
    $global:AdUserFixtures=@([pscustomobject]@{Name='Synthetic'; SamAccountName='=synthetic'; Enabled=$true;
        mail='support@example.invalid'; pager=''; info='Existing notes';
        lastLogonTimestamp=(Get-Date).AddDays(-90).ToFileTimeUtc(); ProtectedFromAccidentalDeletion=$false;
        adminCount=0; userAccountControl=512; ObjectClass='user'; ObjectGUID=[guid]::NewGuid(); DistinguishedName='CN=Synthetic,DC=example,DC=invalid'})
    function New-TestComputer([string]$Name,[string]$Parent,[int]$Days=2,[int]$Uac=4096) {
        [pscustomobject]@{Name=$Name; DNSHostName=($Name+'.example.invalid'); lastLogonTimestamp=(Get-Date).AddDays(-$Days).ToFileTimeUtc();
            ProtectedFromAccidentalDeletion=$false; adminCount=0; userAccountControl=$Uac; ObjectClass='computer';
            ObjectGUID=[guid]::NewGuid(); DistinguishedName="CN=$Name,$Parent"; whenCreated=(Get-Date).AddHours(-8)}
    }
    $container='OU=Computadores,OU=Regionais,DC=example,DC=invalid'
    $forgotten=New-TestComputer 'EST-DEF456' $container
    $global:AdComputerFixtures=@(
        $forgotten,
        (New-TestComputer 'EST-ABC123' 'OU=Computadores,OU=Espirito Santo,OU=Regionais,DC=example,DC=invalid'),
        (New-TestComputer 'EST-NEST12' ('CN=Child,'+$container)),
        (New-TestComputer 'EST-ABC789' 'OU=Computers,DC=example,DC=invalid'),
        (New-TestComputer 'DESKTOP-OLD1234' 'OU=Devices,DC=example,DC=invalid' 90),
        (New-TestComputer 'DESKTOP-NEW1234' 'OU=Devices,DC=example,DC=invalid'),
        (New-TestComputer 'EST-DC1234' 'OU=Domain Controllers,DC=example,DC=invalid' 90 8192)
    )
    $global:AdGroupFixtures=@([pscustomobject]@{SamAccountName='GGS_Suporte_EspiritoSanto'; ObjectGUID=[guid]::NewGuid(); DistinguishedName='CN=GGS_Suporte_EspiritoSanto,OU=Grupos,OU=Espirito Santo,OU=Regionais,DC=example,DC=invalid'})
    $global:RegionalRoots=@([pscustomobject]@{Name='Regionais'; DistinguishedName='OU=Regionais,DC=example,DC=invalid'})
    $global:ComputerFolders=@(
        [pscustomobject]@{Name='Computadores'; DistinguishedName='OU=Computadores,OU=Espirito Santo,OU=Regionais,DC=example,DC=invalid'},
        [pscustomobject]@{Name='Computadores'; DistinguishedName='OU=Computadores,OU=Regionais,DC=example,DC=invalid'}
    )
    $global:AdOuFixtures=@([pscustomobject]@{Name='EST'; DistinguishedName='OU=EST,DC=example,DC=invalid'})
    $global:GroupMembers=@([pscustomobject]@{objectClass='user'; DistinguishedName=$global:AdUserFixtures[0].DistinguishedName})
    Import-Module ActiveDirectory
    $config=Get-Content (Join-Path $root 'config.example.json') -Raw | ConvertFrom-Json
    $config.MaxChangePercent=100
    $configPath=Join-Path $temp 'config.json'
    $config | ConvertTo-Json -Depth 8 | Set-Content $configPath -Encoding UTF8
    Assert ((Get-ComputerDecision $global:AdComputerFixtures[4] $config) -eq 'DeleteInactiveComputer') 'inatividade tem prioridade unica'
    Assert ((Get-UnifiedComputerDisposition $global:AdComputerFixtures[5] $config $container) -eq 'DeleteMicrosoftHostname') 'nome Microsoft com mais de seis horas'
    Assert (Test-ProtectedObject $global:AdComputerFixtures[6] $config) 'DC protegido'
    $rodc=New-TestComputer 'RODC-SYNTHETIC' 'OU=Domain Controllers,DC=example,DC=invalid' 90 (4096 -bor 67108864)
    Assert (Test-ProtectedObject $rodc $config) 'RODC protegido sem depender de adminCount ou protecao de exclusao'
    Assert ($null -eq (Get-ComputerDecision $forgotten $config)) 'localizacao em Computers nao autoriza exclusao'
    $clock=[datetime]::SpecifyKind([datetime]'2026-12-17T20:00:00',[DateTimeKind]::Utc)
    $ageCase=New-TestComputer 'DESKTOP-ABC1234' 'OU=Devices,DC=example,DC=invalid' 90
    $ageCase.whenCreated=$clock.AddHours(-8)
    Assert ((Get-UnifiedComputerDisposition $ageCase $config $container $clock) -eq 'DeleteMicrosoftHostname') 'exemplo criado as 12h pode excluir as 20h'
    $ageCase.whenCreated=$clock.AddHours(-4)
    Assert ((Get-UnifiedComputerDisposition $ageCase $config $container $clock) -eq 'GracePeriod') 'exemplo criado as 16h permanece as 20h'
    Assert ($null -eq (Get-ComputerDecision $ageCase $config $clock)) 'inatividade nao contorna carencia de seis horas'
    $ageCase.whenCreated=$clock.AddHours(-6)
    Assert ((Get-UnifiedComputerDisposition $ageCase $config $container $clock) -eq 'GracePeriod') 'seis horas exatas preserva'
    $ageCase.whenCreated=$clock.AddHours(-6).AddTicks(-1)
    Assert ((Get-UnifiedComputerDisposition $ageCase $config $container $clock) -eq 'DeleteMicrosoftHostname') 'mais de seis horas torna elegivel'
    $ageCase.whenCreated=[datetimeoffset]'2026-12-17T17:00:00+03:00'
    Assert ((Get-UnifiedComputerDisposition $ageCase $config $container $clock) -eq 'GracePeriod') 'comparacao normalizada UTC'
    foreach ($invalid in @($null,'invalid',$clock.AddHours(1))) {
        $ageCase.whenCreated=$invalid
        Assert ((Get-UnifiedComputerDisposition $ageCase $config $container $clock) -eq 'CreationUnknown') 'criacao ausente invalida ou futura bloqueia'
    }
    $ageCase.whenCreated=$clock.AddHours(-8)
    $ageCase | Add-Member -NotePropertyName whenChanged -NotePropertyValue $clock
    Assert ((Get-UnifiedComputerDisposition $ageCase $config $container $clock) -eq 'DeleteMicrosoftHostname') 'whenChanged nao reinicia a carencia'
    $ageCase.Name='DESKTOP-CUSTOMNAME'
    Assert ((Get-UnifiedComputerDisposition $ageCase $config $container $clock) -eq 'UnknownHostname') 'nome parecido mas nao Microsoft exato exige Infra'
    $found=@(Get-ComputersInReviewContainer 'dc.example.invalid' $container)
    Assert ($found.Count -eq 1 -and $found[0].ObjectGUID -eq $forgotten.ObjectGUID) 'consulta CN Computers apenas filhos diretos'
    $wideBefore=$global:WideQueries; $containerBefore=$global:ContainerQueries; $domainCount=0
    $unifiedFound=@(Get-UnifiedComputers 'dc.example.invalid' 'DC=example,DC=invalid' -TotalCount ([ref]$domainCount) -ReviewContainerDN $container)
    Assert ($unifiedFound.Count -eq 3 -and $domainCount -eq 7) 'uniao seleciona pasta padrao e Desktop no dominio'
    Assert ($global:WideQueries -eq $wideBefore+1 -and $global:ContainerQueries -eq $containerBefore) 'uniao usa uma unica consulta de computadores'
    $legacyComputer=New-TestComputer 'EST-OLD999' 'CN=Computers,DC=example,DC=invalid'
    $snapshot=$global:AdComputerFixtures; $global:AdComputerFixtures+=@($legacyComputer)
    $withoutLegacy=@(Get-UnifiedComputers 'dc.example.invalid' 'DC=example,DC=invalid' -ReviewContainerDN $container)
    Assert (@($withoutLegacy | Where-Object ObjectGUID -eq $legacyComputer.ObjectGUID).Count -eq 0 -and $withoutLegacy.Count -eq 3) 'Computers da raiz nao e mais alvo de pendencia regional'
    $global:AdComputerFixtures=$snapshot
    $both=New-TestComputer 'DESKTOP-BOTH123' $container
    $escaped=New-TestComputer 'ODD,NAME' $container; $escaped.DistinguishedName='CN=ODD\,NAME,'+$container
    $snapshot=$global:AdComputerFixtures; $global:AdComputerFixtures += @($both,$escaped)
    $unionWithBoth=@(Get-UnifiedComputers 'dc.example.invalid' 'DC=example,DC=invalid' -ReviewContainerDN $container)
    Assert (@($unionWithBoth | Where-Object ObjectGUID -eq $both.ObjectGUID).Count -eq 1) 'maquina nas duas condicoes nao e duplicada'
    Assert (@($unionWithBoth | Where-Object ObjectGUID -eq $escaped.ObjectGUID).Count -eq 1) 'consulta unificada preserva DN escapado'
    $global:AdComputerFixtures=$snapshot
    $ignoredComputer=New-TestComputer 'DESKTOP-DEL1234' 'OU=Computadores,OU=Demitidos,OU=Regionais,DC=example,DC=invalid'
    $global:AdComputerFixtures=@($ignoredComputer)+$snapshot
    $sourceEvidence=$null
    $withoutIgnored=@(Get-UnifiedComputers 'dc.example.invalid' 'DC=example,DC=invalid' -BaselineEvidence ([ref]$sourceEvidence) -ReviewContainerDN $container)
    Assert ($withoutIgnored.Count -eq 3 -and @($sourceEvidence.ToArray() | Where-Object ObjectGUID -eq $ignoredComputer.ObjectGUID).Count -eq 0) 'consulta ignora arquivos de demitidos tambem na evidencia da baseline'
    Assert (Test-ProtectedObject $ignoredComputer $config) 'releitura em pasta excluida impede exclusao'
    $global:AdComputerFixtures=$snapshot
    $groups=@(Get-RegionalGroups 'dc.example.invalid' 'DC=example,DC=invalid' $global:AdComputerFixtures)
    Assert ($groups.Count -eq 1 -and $groups[0].Prefix -eq 'EST') 'grupo descoberto pela pasta da regional'
    Assert ($groups[0].GroupName -eq 'GGS_Suporte_EspiritoSanto' -and $groups[0].EvidenceCount -eq 1 -and $groups[0].Status -eq 'Ready') 'baseline deriva sigla do hostname e grupo delegado na Security'
    Assert ($global:LastGroupFilter -like '*(name=GGS_Suporte_*)*' -and $global:LastGroupBase -eq 'DC=example,DC=invalid') 'descoberta busca nome e sam no dominio sem presumir local dos grupos'
    $originalGroup=$global:AdGroupFixtures[0]
    $nestedGroup=$originalGroup.PSObject.Copy()
    $nestedGroup.SamAccountName='legacy-support'
    $nestedGroup | Add-Member -NotePropertyName Name -NotePropertyValue 'GGS_Suporte_EspiritoSanto'
    $nestedGroup.DistinguishedName='CN=Support,OU=Seguranca,OU=Grupos,OU=Espirito Santo,OU=Regionais,DC=example,DC=invalid'
    $outsideGroup=[pscustomobject]@{Name='GGS_Suporte_Outside';SamAccountName='outside-support';ObjectGUID=[guid]::NewGuid();DistinguishedName='CN=Outside,OU=Grupos,DC=example,DC=invalid'}
    $global:AdGroupFixtures=@($nestedGroup,$outsideGroup)
    $diagnostics=$null
    $nestedGroups=@(Get-RegionalGroups 'dc.example.invalid' 'DC=example,DC=invalid' $global:AdComputerFixtures -GroupDiagnostics ([ref]$diagnostics))
    Assert ($nestedGroups[0].Status -eq 'Ready' -and $nestedGroups[0].GroupName -eq 'GGS_Suporte_EspiritoSanto') 'grupo e associado por SID na ACL independentemente da subpasta'
    Assert ($diagnostics.Count -eq 2 -and @($diagnostics.ToArray() | Where-Object Status -eq 'SemRegionalAssociada').Count -eq 1) 'grupo externo e diagnosticado sem associacao por semelhanca de nome'
    Assert ($nestedGroups[0].GroupCount -eq 1 -and $nestedGroups[0].GroupStatus -eq 'Ready' -and $nestedGroups[0].PrefixStatus -eq 'Unique') 'situacao de grupo e sigla ficam separadas'
    $global:AdGroupFixtures=@($originalGroup)
    $testRegional='OU=Espirito Santo,OU=Regionais,DC=example,DC=invalid'
    $central=$originalGroup.PSObject.Copy(); $central.DistinguishedName='CN=Central Support,OU=Grupos de Seguranca,DC=example,DC=invalid'
    $corporate=[pscustomobject]@{Name='GGS_Suporte_Corporativo';SamAccountName='GGS_Suporte_Corporativo';ObjectGUID=[guid]::NewGuid();SID='S-1-5-21-1000-2000-3000-999';DistinguishedName='CN=Corporate,OU=Grupos de Seguranca,DC=example,DC=invalid'}
    $allowRule=[pscustomobject]@{IdentityReference=[string]$central.SID;ActiveDirectoryRights=32;AccessControlType='Allow';IsInherited=$false}
    $corporateRule=[pscustomobject]@{IdentityReference=$corporate.SID;ActiveDirectoryRights=32;AccessControlType='Allow';IsInherited=$true}
    $global:AdGroupFixtures=@($central,$corporate)
    $global:AclByDN[$testRegional]=@($allowRule,$allowRule,$corporateRule)
    $aclDiagnostics=$null
    $centralBaseline=@(Get-RegionalGroups 'dc.example.invalid' 'DC=example,DC=invalid' $global:AdComputerFixtures -GroupDiagnostics ([ref]$aclDiagnostics))
    Assert ($centralBaseline[0].Status -eq 'Ready' -and $centralBaseline[0].GroupGuid -eq $central.ObjectGUID -and $centralBaseline[0].GroupCount -eq 1) 'grupo centralizado com Allow na regional e associado sem duplicar ACEs'
    Assert (@($aclDiagnostics.ToArray() | Where-Object Status -eq 'IgnoradoInfra').Count -eq 1 -and @($aclDiagnostics.ToArray() | Where-Object Status -eq 'RegionalIdentificada').Count -eq 1) 'Corporativo nao disputa suporte regional e SID comprova vinculo'
    $allowRule.IsInherited=$true
    $inheritedBaseline=@(Get-RegionalGroups 'dc.example.invalid' 'DC=example,DC=invalid' $global:AdComputerFixtures)
    Assert ($inheritedBaseline[0].Status -eq 'Ready' -and $global:AclIncludedInherited) 'delegacao herdada tambem e consultada na Security da regional'
    $denyRule=[pscustomobject]@{IdentityReference=$central.SID;ActiveDirectoryRights=32;AccessControlType='Deny';IsInherited=$false}
    $global:AclByDN[$testRegional]=@($allowRule,$denyRule,$corporateRule)
    $deniedDiagnostics=$null
    $deniedBaseline=@(Get-RegionalGroups 'dc.example.invalid' 'DC=example,DC=invalid' $global:AdComputerFixtures -GroupDiagnostics ([ref]$deniedDiagnostics))
    Assert ($deniedBaseline[0].Status -ne 'Ready' -and @($deniedDiagnostics.ToArray() | Where-Object Status -eq 'PermissaoNegadaOuMista').Count -eq 1) 'Deny para o mesmo SID impede encaminhamento automatico'
    $global:AdGroupFixtures=@($originalGroup); $global:AclByDN[$testRegional]=@()
    $noDelegation=@(Get-RegionalGroups 'dc.example.invalid' 'DC=example,DC=invalid' $global:AdComputerFixtures)
    Assert ($noDelegation[0].Status -eq 'MissingGroup') 'localizacao do grupo dentro da regional nao substitui permissao na Security'
    $global:AclByDN.Clear()
    $structure=Get-RegionalStructure 'dc.example.invalid' 'DC=example,DC=invalid'
    Assert ($structure.ReviewContainerDN -eq $container) 'pasta de pendencias e a Computadores diretamente em Regionais'
    $foldersBefore=$global:ComputerFolders
    $global:ComputerFolders=@($foldersBefore | Where-Object DistinguishedName -ne $container)
    $missingReview=$false
    try { Get-RegionalStructure 'dc.example.invalid' 'DC=example,DC=invalid' | Out-Null } catch { $missingReview=$true }
    Assert $missingReview 'ausencia da pasta correta nao redireciona para Computers da raiz'
    $global:ComputerFolders=$foldersBefore
    $invalidRoot=$false
    try { Get-RegionalGroups 'dc.example.invalid' '' @() | Out-Null } catch { $invalidRoot=$true }
    Assert $invalidRoot 'baseline rejeita raiz de busca indefinida'
    foreach ($ignored in @('Demitidos','Block_Rev_Acesso','Block_Rev_Acessos')) {
        Assert (Test-IgnoredContainer "CN=PC,OU=Computadores,OU=$ignored,OU=Regionais,DC=example,DC=invalid") 'pastas excluidas respeitadas'
    }
    Assert (-not (Test-IgnoredContainer 'CN=Demitidos,OU=Ativos,DC=example,DC=invalid')) 'nome do objeto nao equivale a pasta excluida'
    Assert (-not (Test-IgnoredContainer 'CN=User\,OU=Demitidos,OU=Ativos,DC=example,DC=invalid')) 'DN escapado nao simula pasta excluida'
    $savedFolders=$global:ComputerFolders; $savedGroups=$global:AdGroupFixtures
    $evidence=@($global:AdComputerFixtures)
    foreach ($case in @(
        @{State='Alagoas'; Regional='Regional Alagoas'; Prefix='ALG'},
        @{State='Rio_de_Janeiro'; Regional='Macae'; Prefix='MAC'},
        @{State='Sao_Paulo'; Regional='Campinas'; Prefix='CAM'},
        @{State='Rio_Grande_do_Sul'; Regional='Rudder'; Prefix='RUD'}
    )) {
        $regionalDN="OU=$($case.Regional),OU=$($case.State),OU=Regionais,DC=example,DC=invalid"
        $folderDN='OU=Computadores,'+$regionalDN
        $global:ComputerFolders += [pscustomobject]@{Name='Computadores';DistinguishedName=$folderDN}
        $global:AdGroupFixtures += [pscustomobject]@{SamAccountName=('GGS_Suporte_'+$case.Regional);ObjectGUID=[guid]::NewGuid();DistinguishedName=('CN=Support,OU=Grupos,'+$regionalDN)}
        $evidence += New-TestComputer ($case.Prefix+'-123456') $folderDN
    }
    foreach ($ignored in @('Demitidos','Block_Rev_Acesso','Block_Rev_Acessos')) {
        $badFolder="OU=Computadores,OU=Regional Inativa,OU=$ignored,OU=Regionais,DC=example,DC=invalid"
        $global:ComputerFolders += [pscustomobject]@{Name='Computadores';DistinguishedName=$badFolder}
        $evidence += New-TestComputer 'DEL-123456' $badFolder
    }
    $evidence+=New-TestComputer 'GEN-123456' 'OU=Computadores,OU=Regionais,DC=example,DC=invalid'
    $nestedBaseline=@(Get-RegionalGroups 'dc.example.invalid' 'DC=example,DC=invalid' $evidence)
    Assert (@($nestedBaseline | Where-Object Status -eq 'Ready').Count -eq 5) 'baseline percorre estados intermediarios sem lista fixa'
    Assert (@($nestedBaseline | Where-Object Prefix -in @('DEL','GEN')).Count -eq 0) 'pastas excluidas e Computadores generico nao viram regionais'
    $evidence+=New-TestComputer 'EST-OTHER1' 'OU=Computadores,OU=Regional Alagoas,OU=Alagoas,OU=Regionais,DC=example,DC=invalid'
    $ambiguous=@(Get-RegionalGroups 'dc.example.invalid' 'DC=example,DC=invalid' $evidence)
    Assert (@($ambiguous | Where-Object { $_.Prefix -eq 'EST' -and $_.Status -eq 'AmbiguousPrefix' }).Count -eq 2) 'sigla em duas regionais bloqueia roteamento automatico'
    Assert (@($ambiguous | Where-Object { $_.Prefix -eq 'EST' -and $_.GroupStatus -eq 'Ready' }).Count -eq 2) 'conflito de sigla nao oculta grupos encontrados'
    $shared=@(Resolve-SharedRegionalSupport $ambiguous)
    $sharedReady=@($shared | Where-Object { $_.Prefix -eq 'EST' -and $_.Status -eq 'Ready' })
    Assert ($sharedReady.Count -eq 1 -and $sharedReady[0].SupportGroupGuids.Count -eq 2 -and -not $sharedReady[0].RegionalDN) 'mesmos destinatarios permitem encaminhamento sem escolher regional arbitraria'
    Assert (@(Get-RegionalResolutionRequests $shared @()).Count -eq 0) 'suporte compartilhado dispensa decisao administrativa'
    $sharedRecipients=@(Get-RegionalRecipients $forgotten $shared 'dc.example.invalid' -ReviewContainerDN $container)
    Assert ($sharedRecipients.Count -eq 1 -and $sharedRecipients[0] -eq 'support@example.invalid') 'suporte compartilhado recebe uma unica copia por email'
    $sharedGuid=[string]$sharedReady[0].SupportGroupGuids[0]
    $global:MembersByGroup[$sharedGuid]=@()
    Assert (@(Resolve-SharedRegionalSupport $ambiguous | Where-Object { $_.Prefix -eq 'EST' -and $_.Status -eq 'Ready' }).Count -eq 0) 'grupo vazio nao permite equivalencia de suporte'
    Assert (@(Get-RegionalRecipients $forgotten $shared 'dc.example.invalid' -ReviewContainerDN $container).Count -eq 0) 'mudanca nos destinatarios bloqueia envio compartilhado na releitura'
    $global:MembersByGroup[$sharedGuid]='Fail'
    Assert (@(Resolve-SharedRegionalSupport $ambiguous | Where-Object { $_.Prefix -eq 'EST' -and $_.Status -eq 'Ready' }).Count -eq 0) 'falha na consulta mantem ambiguidade'
    $otherDN='CN=Other Support,DC=example,DC=invalid'
    $global:MembersByGroup[$sharedGuid]=@([pscustomobject]@{objectClass='user';DistinguishedName=$otherDN})
    $supportIndex=@{}; $supportIndex[$global:AdUserFixtures[0].DistinguishedName]=$global:AdUserFixtures[0]
    $supportIndex[$otherDN]=[pscustomobject]@{Enabled=$true;mail='other@example.invalid'}
    Assert (@(Resolve-SharedRegionalSupport $ambiguous -UserIndex $supportIndex | Where-Object { $_.Prefix -eq 'EST' -and $_.Status -eq 'Ready' }).Count -eq 0) 'destinatarios diferentes exigem decisao administrativa'
    $global:MembersByGroup.Clear()
    $decisionCatalog=$null
    $null=Get-RegionalGroups 'dc.example.invalid' 'DC=example,DC=invalid' $evidence -GroupDiagnostics ([ref]$decisionCatalog)
    $requests=@(Get-RegionalResolutionRequests $ambiguous $decisionCatalog.ToArray())
    Assert ($requests.Count -eq 1 -and $requests[0].Options.Count -eq 2 -and $requests[0].RegionalCandidates.Count -eq 2) 'pendencia apresenta todas as regionais e grupos encontrados'
    $repeat=@(Get-RegionalResolutionRequests @($ambiguous | Sort-Object RegionalDN -Descending) $decisionCatalog.ToArray())
    Assert ($requests[0].Id -eq $repeat[0].Id) 'id da pendencia e estavel sem depender da ordem de coleta'
    $choice=$requests[0].Options[0]
    $approval=[pscustomobject]@{Id=[guid]::NewGuid().ToString(); Server='dc.example.invalid';Prefix='EST';GroupGuid=$choice.GroupGuid;
        RegionalDN=$choice.RegionalDN;Active=$true;ApprovedBy='EXAMPLE\administrator';AtUtc=[datetime]::UtcNow.ToString('o');Reason='Synthetic review'}
    Write-MaintenanceEvent (Join-Path $temp 'regional-decisions.jsonl') $approval
    $approved=@(Merge-RegionalDecisions $ambiguous $decisionCatalog.ToArray() @(Read-RegionalDecisions $temp))
    $ready=@($approved | Where-Object { $_.Prefix -eq 'EST' -and $_.Status -eq 'Ready' })
    Assert ($ready.Count -eq 1 -and $ready[0].GroupGuid -eq $choice.GroupGuid -and $ready[0].ApprovedBy -eq $approval.ApprovedBy) 'decisao persistida prevalece com autoria sem alterar observacoes'
    Assert (@(Get-RegionalMapping $forgotten $approved 'dc.example.invalid' $container).Count -eq 1) 'roteamento consome exatamente o destino administrativo aprovado'
    Assert (@(Get-RegionalResolutionRequests $approved $decisionCatalog.ToArray()).Count -eq 0) 'decisao valida encerra a pendencia'
    Assert (@($ambiguous | Where-Object { $_.Prefix -eq 'EST' -and $_.Status -eq 'AmbiguousPrefix' }).Count -eq 2) 'aplicacao de decisao nao modifica evidencias originais'
    $manual=$approval.PSObject.Copy(); $manual.GroupGuid=$decisionCatalog[2].GroupGuid; $manual.RegionalDN=$decisionCatalog[2].RegionalDN
    $manualResult=@(Merge-RegionalDecisions $ambiguous $decisionCatalog.ToArray() @($manual))
    Assert (@($manualResult | Where-Object { $_.Prefix -eq 'EST' -and $_.Status -eq 'Ready' -and $_.GroupGuid -eq $manual.GroupGuid }).Count -eq 1) 'outro destino valido pode estar fora das opcoes derivadas dos hostnames'
    $remainingCatalog=@($decisionCatalog.ToArray() | Where-Object GroupGuid -ne $choice.GroupGuid)
    $invalidated=@(Merge-RegionalDecisions $ambiguous $remainingCatalog @($approval))
    Assert (@($invalidated | Where-Object { $_.Prefix -eq 'EST' -and $_.Status -eq 'Ready' }).Count -eq 0) 'grupo removido invalida decisao sem escolher alternativa automaticamente'
    $movedCatalog=@($decisionCatalog.ToArray() | ForEach-Object { $copy=$_.PSObject.Copy(); if ($copy.GroupGuid -eq $choice.GroupGuid) { $copy.RegionalDN='OU=Outra regional,DC=example,DC=invalid' }; $copy })
    $movedResult=@(Merge-RegionalDecisions $ambiguous $movedCatalog @($approval))
    Assert (@($movedResult | Where-Object { $_.Prefix -eq 'EST' -and $_.Status -eq 'Ready' }).Count -eq 0) 'mudanca de regional invalida decisao mesmo com GUID preservado'
    $decisionSnapshot=Join-Path $temp 'decision-baseline.json'
    Write-RegionalBaseline $decisionSnapshot $ambiguous -Requests $requests -Catalog $decisionCatalog.ToArray()
    $savedDecisionSnapshot=Get-Content -LiteralPath $decisionSnapshot -Raw -Encoding UTF8 | ConvertFrom-Json
    Assert ($savedDecisionSnapshot.Version -eq 3 -and $savedDecisionSnapshot.Requests[0].Options.Count -eq 2 -and $savedDecisionSnapshot.GroupCatalog.Count -gt 1) 'snapshot preserva catalogo e opcoes para comando administrativo'
    $revoked=$approval.PSObject.Copy(); $revoked.Id=[guid]::NewGuid().ToString(); $revoked.Active=$false
    Write-MaintenanceEvent (Join-Path $temp 'regional-decisions.jsonl') $revoked
    $revokedRecords=@(Merge-RegionalDecisions $ambiguous $decisionCatalog.ToArray() @(Read-RegionalDecisions $temp))
    $reopened=@(Get-RegionalResolutionRequests $revokedRecords $decisionCatalog.ToArray() @(Read-RegionalDecisions $temp))
    Assert ($reopened.Count -eq 1 -and $reopened[0].Id -ne $requests[0].Id) 'revogacao reabre revisao com id novo para novo aviso'
    $notice=Get-RegionalResolutionNotice $requests[0] @('admins@example.invalid') $temp $false
    Assert ($notice.To[0] -eq 'admins@example.invalid' -and $notice.Cc.Count -eq 0 -and ($notice.Items -join ' ') -like '*Outro destino*') 'aviso administrativo contem opcoes e alternativa manual sem enviar ao suporte'
    Remove-Item -LiteralPath (Join-Path $temp 'regional-decisions.jsonl')
    $global:ComputerFolders=$savedFolders; $global:AdGroupFixtures=$savedGroups
    $noEvidence=@(Get-RegionalGroups 'dc.example.invalid' 'DC=example,DC=invalid' @())
    Assert ($noEvidence.Count -eq 1 -and $noEvidence[0].Status -eq 'NoEvidence') 'regional vazia permanece registrada sem inventar sigla'
    $global:AdGroupFixtures += [pscustomobject]@{SamAccountName='GGS_Suporte_Duplicate'; ObjectGUID=[guid]::NewGuid(); DistinguishedName='CN=Duplicate,OU=Grupos,OU=Espirito Santo,OU=Regionais,DC=example,DC=invalid'}
    $duplicateGroup=@(Get-RegionalGroups 'dc.example.invalid' 'DC=example,DC=invalid' $global:AdComputerFixtures)
    Assert ($duplicateGroup[0].Status -eq 'AmbiguousGroup') 'dois grupos na mesma regional bloqueiam escolha por adivinhacao'
    $multiCatalog=$null
    $null=Get-RegionalGroups 'dc.example.invalid' 'DC=example,DC=invalid' $global:AdComputerFixtures -GroupDiagnostics ([ref]$multiCatalog)
    $multiShared=@(Resolve-SharedRegionalSupport $duplicateGroup -Catalog $multiCatalog.ToArray())
    Assert (@($multiShared | Where-Object Status -eq 'Ready').Count -eq 1 -and @($multiShared | Where-Object Status -eq 'Ready')[0].SupportGroupGuids.Count -eq 2) 'dois grupos delegados na mesma regional com mesmos destinatarios compartilham encaminhamento'
    $global:AdGroupFixtures=$savedGroups
    Assert (@(Get-RegionalMapping $forgotten $groups 'dc.example.invalid' $container).Count -eq 1) 'maquina em Computers encontra regional por sigla'
    Assert (@(Get-RegionalMapping $global:AdComputerFixtures[2] $groups 'dc.example.invalid' $container).Count -eq 0) 'subpasta nao recebe excecao de roteamento'
    $cache=@{}; $cache[$global:AdUserFixtures[0].DistinguishedName]=$global:AdUserFixtures[0]
    $readsBefore=$global:IdentityReads
    $recipients=@(Get-RegionalRecipients $forgotten $groups 'dc.example.invalid' -UserIndex $cache -ReviewContainerDN $container)
    Assert ($recipients.Count -eq 1 -and $recipients[0] -eq 'support@example.invalid') 'email do grupo regional correto'
    Assert ($readsBefore -eq $global:IdentityReads) 'membro ja coletado nao e relido'
    $savedMembers=$global:GroupMembers
    $global:GroupMembers += [pscustomobject]@{objectClass='user';DistinguishedName='CN=Excluded,OU=Demitidos,OU=Regionais,DC=example,DC=invalid'}
    $safeRecipients=@(Get-RegionalRecipients $forgotten $groups 'dc.example.invalid' -UserIndex $cache -ReviewContainerDN $container)
    Assert ($global:IdentityReads -eq $readsBefore -and $safeRecipients.Count -eq 1) 'membros em pasta excluida nao sao consultados nem notificados'
    $global:GroupMembers=$savedMembers
    Assert (@(Get-RegionalRecipients $forgotten ($groups+$groups) 'dc.example.invalid' -ReviewContainerDN $container).Count -eq 0) 'sigla ambigua fica somente com Infra'
    $standalone=Join-Path $temp 'Testar-ProjetoAD.ps1'
    & (Join-Path $root 'Build-ReadOnlyTest.ps1') -Destination $standalone | Out-Null
    $usersOnlyReport=Join-Path $temp 'users-only'
    $groupBaseBefore=$global:LastGroupBase; $wideBeforeUsers=$global:WideQueries
    $global:RejectWideQueries=$true; $global:FailRegionalRoot=$true
    $savedPager=$global:AdUserFixtures[0].pager; $global:AdUserFixtures[0].pager='543D  003710'
    & $standalone -OnlyUsers -Server 'dc.example.invalid' -OutputPath $usersOnlyReport | Out-Null
    $userSummary=Get-Content (Join-Path $usersOnlyReport 'resumo.json') -Raw | ConvertFrom-Json
    Assert ($userSummary.ColetaADCompleta -and $userSummary.Escopo -eq 'SomenteUsuarios' -and $userSummary.Usuarios -eq 1 -and $userSummary.Computadores -eq 0) 'modo usuarios coleta apenas usuarios sem dependencia da estrutura regional'
    Assert ($userSummary.PagerInvalido -eq 0 -and $global:AdUserFixtures[0].pager -ceq '543D  003710') 'Pager alfanumerico correto nao gera alerta e permanece intacto na coleta'
    Assert ($global:WideQueries -eq $wideBeforeUsers -and $global:LastGroupBase -eq $groupBaseBefore -and $userSummary.BaselineAdiadaV2 -and -not (Test-Path (Join-Path $usersOnlyReport 'baseline-regionais.json'))) 'modo usuarios nao consulta computadores grupos nem publica baseline'
    Assert ((Test-Path (Join-Path $usersOnlyReport 'pagers-invalidos.csv')) -and -not $userSummary.HostnameMicrosoftAvaliado -and -not $userSummary.ConsultaPastaPendenteCompleta) 'modo usuarios exporta relatorio Pager com escopo correto'
    $global:RejectWideQueries=$false; $global:FailRegionalRoot=$false; $global:AdUserFixtures[0].pager=$savedPager
    $report=Join-Path $temp 'complete'
    & $standalone -Server 'dc.example.invalid' -OutputPath $report -InfraEmails 'infra@example.invalid' | Out-Null
    $summary=Get-Content (Join-Path $report 'resumo.json') -Raw | ConvertFrom-Json
    Assert ($summary.ColetaADCompleta -and $summary.Usuarios -eq 1 -and $summary.Computadores -eq 7) 'coleta completa preserva escopo de usuarios e computadores'
    Assert ($summary.ComputadoresNaPastaPendente -eq 1 -and $summary.ConsultaPastaPendenteCompleta) 'resumo localiza pendencia real no container'
    $baselineFile=Join-Path $report 'baseline-regionais.json'
    Assert ($summary.BaselineAdiadaV2 -and -not (Test-Path $baselineFile)) 'coleta V1 nao publica baseline'
    Assert (-not (Test-Path (Join-Path $report 'grupos-suporte-descobertos.csv')) -and $summary.Encaminhamento -eq 'SomenteInfra') 'coleta V1 nao gera diagnostico de grupos e encaminha apenas para Infra'
    Assert ($summary.ExcluiriaPorInatividade -eq 1 -and $summary.ExcluiriaPorHostname -eq 1 -and $summary.CandidatosComAmbosMotivos -eq 1) 'motivos sem duplicar exclusao'
    Assert ($summary.LoteUsuariosBloqueado -and $summary.LoteComputadoresBloqueado) 'limites padrao bloqueiam lotes percentuais'
    Assert ($global:Writes -eq 0 -and $global:Deletes -eq 0) 'diagnostico nunca altera AD'
    $pending=@(Import-Csv (Join-Path $report 'computadores-pendentes.csv') -Delimiter ';')
    Assert ($pending.Count -eq 1 -and $pending[0].Computador -eq 'EST-DEF456') 'CSV nao inclui OU homonima nem subpasta'
    $alerts=Get-Content (Join-Path $report 'previa-alertas.json') -Raw | ConvertFrom-Json
    $notice=@($alerts | Where-Object Tipo -eq 'ComputadoresPendentes')[0]
    Assert ($notice.Para[0] -eq 'infra@example.invalid' -and $notice.Cc.Count -eq 0 -and -not $notice.Enviado) 'previa V1 alerta somente Infra'
    $csvUsers=@(Import-Csv (Join-Path $report 'usuarios.csv') -Delimiter ';')
    $monthly=Get-Content (Join-Path $report 'previa-mensal.json') -Raw | ConvertFrom-Json
    Assert ($csvUsers[0].Usuario -eq "'=synthetic" -and $monthly.Acoes[0].Nome -eq '=synthetic') 'CSV seguro sem modificar JSON'
    Assert ($monthly.Simulacao -and -not $monthly.Enviado -and $monthly.TotalProposto -eq 2 -and @($monthly.Acoes | Where-Object Acao -eq 'DeleteMicrosoftHostname').Count -eq 0) 'previa mensal inclui somente inatividade de usuarios e computadores'
    $actionRows=@(Import-Csv (Join-Path $report 'acoes-propostas.csv') -Delimiter ';')
    $inactiveComputerRow=@($actionRows | Where-Object Acao -eq 'DeleteInactiveComputer')[0]
    $inactiveUserRow=@($actionRows | Where-Object Acao -eq 'DisableUser')[0]
    Assert ([int]$inactiveComputerRow.DiasInativos -ge 90 -and $inactiveComputerRow.UltimoLogon -and [int]$inactiveUserRow.DiasInativos -ge 90 -and $inactiveUserRow.UltimoLogon) 'acoes propostas apresentam dias inativos e ultimo logon para usuarios e computadores'
    Assert (@(Import-Csv (Join-Path $report 'tempos.csv') -Delimiter ';' | Where-Object Etapa -eq 'ConsultaUnificadaComputadoresAD').Count -eq 1) 'tempo da consulta unica registrado'
    $tokens=$null; $parseErrors=$null
    $ast=[Management.Automation.Language.Parser]::ParseFile($standalone,[ref]$tokens,[ref]$parseErrors)
    $unsafe=@($ast.FindAll({param($node) $node -is [Management.Automation.Language.CommandAst] -and
        $node.GetCommandName() -match '^(Set|New|Remove|Disable|Enable|Move|Rename|Add|Clear|Restore)-AD|^(Start-Job|New-CimSession|Get-CimInstance|Get-GPResultantSetOfPolicy|Register-ScheduledTask|Invoke-RestMethod|Send-MailMessage)$'},$true))
    Assert ($unsafe.Count -eq 0 -and $parseErrors.Count -eq 0) 'script sem mutacao AD nem sondagens remotas'
    $v2Calls=@($ast.FindAll({param($node) $node -is [Management.Automation.Language.CommandAst] -and
        $node.GetCommandName() -match '^(Get-Regional|Get-SupportGroup|Read-Regional|Write-Regional|Merge-Regional|Resolve-SharedRegional)'},$true))
    Assert ($v2Calls.Count -eq 0) 'script autonomo V1 nao inclui chamadas de baseline V2'
    $only=Join-Path $temp 'only-default'
    $queriesBefore=$global:UserQueries; $wideBefore=$global:WideQueries; $global:RejectWideQueries=$true
    & $standalone -OnlyDefaultContainer -OutputPath $only | Out-Null
    $small=Get-Content (Join-Path $only 'resumo.json') -Raw | ConvertFrom-Json
    Assert ($small.Escopo -eq 'SomenteComputadoresPendentes' -and $small.Computadores -eq 1 -and $small.Usuarios -eq 0) 'modo focalizado consulta somente Computers'
    Assert (-not $small.InatividadeEPagerAvaliados -and -not $small.HostnameMicrosoftAvaliado -and $small.AcoesPropostas -eq 0) 'modo focalizado nao propoe alteracoes'
    Assert ($global:UserQueries -eq $queriesBefore -and $global:WideQueries -eq $wideBefore) 'modo focalizado nao varre dominio inteiro'
    $forgotten.Name='ZZZ-DEF456'
    & $standalone -Server 'dc.example.invalid' -OnlyDefaultContainer -OutputPath (Join-Path $temp 'unmapped') -InfraEmails 'infra@example.invalid' | Out-Null
    $fallbackAlerts=Get-Content (Join-Path $temp 'unmapped/previa-alertas.json') -Raw | ConvertFrom-Json
    $fallback=@($fallbackAlerts | Where-Object Tipo -eq 'ComputadoresPendentes')[0]
    Assert ($fallback.Para[0] -eq 'infra@example.invalid' -and $fallback.Cc.Count -eq 0) 'sigla sem regional encaminha somente para Infra'
    $forgotten.Name='EST-DEF456'
    $saved=$global:AdComputerFixtures
    $global:AdComputerFixtures=@($saved | Where-Object ObjectGUID -ne $forgotten.ObjectGUID)
    & $standalone -Server 'dc.example.invalid' -OnlyDefaultContainer -OutputPath (Join-Path $temp 'empty') | Out-Null
    $empty=Get-Content (Join-Path $temp 'empty/resumo.json') -Raw | ConvertFrom-Json
    Assert ($empty.ConsultaPastaPendenteCompleta -and $empty.ComputadoresNaPastaPendente -eq 0) 'container vazio e sucesso sem pendencias'
    $global:FailContainer=$true
    & $standalone -Server 'dc.example.invalid' -OnlyDefaultContainer -OutputPath (Join-Path $temp 'failed') | Out-Null
    $failed=Get-Content (Join-Path $temp 'failed/resumo.json') -Raw | ConvertFrom-Json
    Assert (-not $failed.ConsultaPastaPendenteCompleta -and $failed.Falhas -eq 1) 'erro nao equivale a pasta vazia'
    $global:FailContainer=$false; $global:AdComputerFixtures=$saved; $global:RejectWideQueries=$false
    $unifiedSnapshot=$global:AdComputerFixtures
    $young=New-TestComputer 'DESKTOP-YNG1234' 'OU=Devices,DC=example,DC=invalid'; $young.whenCreated=(Get-Date).AddHours(-4)
    $missingDate=New-TestComputer 'DESKTOP-NUL1234' 'OU=Devices,DC=example,DC=invalid'; $missingDate.whenCreated=$null
    $protectedMs=New-TestComputer 'DESKTOP-PRT1234' 'OU=Devices,DC=example,DC=invalid'; $protectedMs.adminCount=1
    $unknown=New-TestComputer 'HOST-UNDEFINED' $container
    $lookalike=New-TestComputer 'DESKTOP-CUSTOMNAME' 'OU=Devices,DC=example,DC=invalid'
    $global:AdComputerFixtures+=@($young,$missingDate,$protectedMs,$unknown,$lookalike)
    $unifiedPath=Join-Path $temp 'unified'
    $userQueriesBefore=$global:UserQueries; $wideBefore=$global:WideQueries; $containerBefore=$global:ContainerQueries
    & $standalone -Server 'dc.example.invalid' -OnlyUnifiedComputers -OutputPath $unifiedPath -InfraEmails 'infra@example.invalid' | Out-Null
    $unifiedSummary=Get-Content (Join-Path $unifiedPath 'resumo.json') -Raw | ConvertFrom-Json
    Assert ($unifiedSummary.ColetaADCompleta -and $unifiedSummary.Escopo -eq 'ComputadoresUnificados') 'diagnostico cobre rotina unificada'
    Assert ($global:UserQueries -eq $userQueriesBefore -and $global:WideQueries -eq $wideBefore+1 -and $global:ContainerQueries -eq $containerBefore) 'diagnostico unificado nao consulta usuarios nem duplica busca de computadores'
    Assert ($unifiedSummary.ComputadoresLidosNoDominio -eq 12 -and $unifiedSummary.ComputadoresSelecionadosUnificacao -eq 8) 'populacao total preservada para limite percentual'
    Assert ($unifiedSummary.ExcluiriaPorHostname -eq 2 -and $unifiedSummary.ExcluiriaPorInatividade -eq 0) 'rotina unificada separa politica de 90 dias'
    Assert ($unifiedSummary.MicrosoftAguardando6Horas -eq 1 -and $unifiedSummary.CriacaoInconclusiva -eq 1 -and $unifiedSummary.NomesDesconhecidos -eq 2) 'resumo distingue carencia data invalida e padrao desconhecido'
    $unifiedAlerts=Get-Content (Join-Path $unifiedPath 'previa-alertas.json') -Raw | ConvertFrom-Json
    $unknownAlert=@($unifiedAlerts | Where-Object Tipo -eq 'HostnameDesconhecido')[0]
    Assert ($unknownAlert.Para[0] -eq 'infra@example.invalid' -and $unknownAlert.Cc.Count -eq 0 -and $unknownAlert.Itens.Count -eq 2) 'desconhecidos seguem somente para Infra'
    Assert (@($unifiedAlerts | Where-Object Tipo -eq 'ProtectedMicrosoftHostname').Count -eq 1) 'objeto protegido e relatado sem exclusao'
    Assert ((Test-Path (Join-Path $unifiedPath 'computadores-operacao-unificada.csv')) -and (Test-Path (Join-Path $unifiedPath 'computadores-nomes-desconhecidos.csv'))) 'relatorios da consulta unificada criados'
    Assert ($global:Deletes -eq 0 -and $global:Writes -eq 0) 'teste unificado permanece somente leitura'
    $global:AdComputerFixtures=$unifiedSnapshot
    $runner=Join-Path $root 'Invoke-AdMaintenance.ps1'
    $inactivityPreview=& $runner -ConfigPath $configPath -StatePath $temp -Routine ComputerInactivity
    Assert ($inactivityPreview.Candidates -eq 1 -and $global:Deletes -eq 0) 'politica de 90 dias tem execucao independente'
    & $runner -ConfigPath $configPath -StatePath $temp -Routine Computers | Out-Null
    $queue=Get-Content (Join-Path $temp 'outbox.jsonl') | ForEach-Object { $_ | ConvertFrom-Json }
    $routed=@($queue | Where-Object { $_.Kind -like 'RegionalPending/*' })[0]
    Assert ($routed.Preview -and $routed.To[0] -eq 'infra@example.invalid' -and $routed.Cc.Count -eq 0) 'executor V1 monitora pendencias com destino somente Infra'
    & $runner -ConfigPath $configPath -StatePath $temp -Routine Computers -Apply -WhatIf | Out-Null
    $previewQueue=@(Get-Content (Join-Path $temp 'outbox.jsonl') | ForEach-Object { $_ | ConvertFrom-Json })
    Assert (@($previewQueue | Where-Object { -not $_.Preview }).Count -eq 0 -and $global:Deletes -eq 0) 'WhatIf nao enfileira avisos reais para envio posterior'
    $operationalBaseline=Join-Path $temp 'baseline-regionais.json'
    Assert (-not (Test-Path $operationalBaseline)) 'executor V1 nao cria baseline operacional'
    $global:FailRegionalRoot=$true; $baselineFailed=$false
    try { & $runner -ConfigPath $configPath -StatePath $temp -Routine Computers -Apply -Confirm:$false | Out-Null } catch { $baselineFailed=$true }
    Assert ($baselineFailed -and -not (Test-Path $operationalBaseline) -and $global:Deletes -eq 0) 'falha na consulta da pasta central impede alteracoes'
    $global:FailRegionalRoot=$false
    $global:FailAcl=$true; $aclReadsBefore=$global:AclReads; $groupBaseBefore=$global:LastGroupBase
    & $runner -ConfigPath $configPath -StatePath $temp -Routine Computers | Out-Null
    Assert ($global:AclReads -eq $aclReadsBefore -and $global:LastGroupBase -eq $groupBaseBefore -and $global:Deletes -eq 0) 'V1 nao depende de Security ou grupos regionais'
    $global:FailAcl=$false
    $config.MaxChanges=1; $config | ConvertTo-Json -Depth 8 | Set-Content $configPath -Encoding UTF8
    $blocked=$false
    try { & $runner -ConfigPath $configPath -StatePath $temp -Routine Computers -Apply -Confirm:$false | Out-Null } catch { $blocked=$true }
    Assert ($blocked -and $global:Deletes -eq 0) 'limite bloqueia exclusoes antes de alterar AD'
    $config.MaxChanges=25; $config | ConvertTo-Json -Depth 8 | Set-Content $configPath -Encoding UTF8
    & $runner -ConfigPath $configPath -StatePath $temp -Apply -Confirm:$false | Out-Null
    Assert ($global:Writes -eq 1 -and -not $global:AdUserFixtures[0].Enabled) 'desativacao pelo adaptador sintetico'
    Assert ($global:AdUserFixtures[0].info.StartsWith('Existing notes') -and ($global:AdUserFixtures[0].userAccountControl -band 2) -eq 2) 'Notes preservado e desativacao atomica'
    $global:AdUserFixtures[0].Enabled=$true; $global:FailWrite=$true; $failedWrite=$false
    try { & $runner -ConfigPath $configPath -StatePath $temp -Apply -Confirm:$false | Out-Null } catch { $failedWrite=$true }
    Assert $failedWrite 'escrita incerta interrompe execucao'
    $global:FailWrite=$false; $retryBlocked=$false
    try { & $runner -ConfigPath $configPath -StatePath $temp -Apply -Confirm:$false | Out-Null } catch { $retryBlocked=$true }
    Assert ($retryBlocked -and $global:Writes -eq 1) 'intencao nao reconciliada impede repeticao'
    $freshYoung=$global:AdComputerFixtures[4].PSObject.Copy(); $freshYoung.whenCreated=(Get-Date).AddHours(-4)
    $global:FreshOverrides[[string]$freshYoung.ObjectGUID]=$freshYoung
    & $runner -ConfigPath $configPath -StatePath $temp -Routine Computers -Apply -Confirm:$false | Out-Null
    Assert ($global:Deletes -eq 1 -and @($global:AdComputerFixtures | Where-Object ObjectGUID -eq $freshYoung.ObjectGUID).Count -eq 1) 'releitura antes de excluir reaplica limite de seis horas'
    $global:FreshOverrides.Clear()
    & $runner -ConfigPath $configPath -StatePath $temp -Routine Computers -Apply -Confirm:$false | Out-Null
    Assert ($global:Deletes -eq 2 -and @($global:AdComputerFixtures | Where-Object ObjectGUID -eq $forgotten.ObjectGUID).Count -eq 1) 'exclusao segue inatividade ou hostname e nao localizacao'
    $global:AdComputerFixtures=@($rodc)
    $beforeDeletes=$global:Deletes
    & $runner -ConfigPath $configPath -StatePath $temp -Routine ComputerInactivity -Apply -Confirm:$false | Out-Null
    Assert ($global:Deletes -eq $beforeDeletes) 'rotina de inatividade preserva RODC antigo'
    $candidate=New-TestComputer 'DESKTOP-ROD1234' 'OU=Devices,DC=example,DC=invalid' 90
    $global:AdComputerFixtures=@($candidate)
    $freshRodc=$candidate.PSObject.Copy(); $freshRodc.userAccountControl=(4096 -bor 67108864)
    $global:FreshOverrides[[string]$candidate.ObjectGUID]=$freshRodc
    foreach ($routine in @('ComputerInactivity','Computers')) {
        & $runner -ConfigPath $configPath -StatePath $temp -Routine $routine -Apply -Confirm:$false | Out-Null
        Assert ($global:Deletes -eq $beforeDeletes) 'releitura RODC impede exclusao por inatividade e por hostname'
    }
} finally {
    $env:PSModulePath=$previousModulePath
    Remove-Module ActiveDirectory -ErrorAction SilentlyContinue
    if ([IO.Path]::GetFullPath($temp).StartsWith([IO.Path]::GetFullPath([IO.Path]::GetTempPath()),[StringComparison]::OrdinalIgnoreCase)) { Remove-Item -LiteralPath $temp -Recurse -Force }
}
Write-Output "$script:checks verificacoes aprovadas (AD sintetico)."
