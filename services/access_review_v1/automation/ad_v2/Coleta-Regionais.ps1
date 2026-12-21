Set-StrictMode -Version Latest

function Get-RegionalParentDN([string]$DN){$DN -replace '^(?:\\.|[^,])+,',''}
function Get-ScopedOuAcl($Context,[string]$DN,[string]$Kind,$Cache){
    if(-not $Cache.ContainsKey($DN)){
        $before=$Context.AclRows.Count;$failures=$Context.Issues.Count
        try{
            $query=@{Identity=$DN;Properties='nTSecurityDescriptor';Server=$Context.Server;ErrorAction='Stop'}
            $object=if($DN -eq $Context.DomainDN){Get-ADObject @query}else{Get-ADOrganizationalUnit @query}
            Add-PilotAcl $Context $object $(if($DN -eq $Context.DomainDN){'DOMINIO'}else{$Kind})
        }catch{$Context.Issues.Add([pscustomobject]@{Etapa=$(if($Kind -eq 'OU_REGIONAL'){'ACL_REGIONAL'}else{'ACL_'+$Kind});Alvo=$DN;Codigo=(Get-SafeError $_)})}
        $Cache[$DN]=@($Context.AclRows|Select-Object -Skip $before)
        $Context.AclFailures[$DN]=$Context.Issues.Count -gt $failures
    }
    return $Cache[$DN]
}
function Get-SupplementalOuCandidates([object[]]$OUs,[object[]]$Regionals){
    $parents=@{};foreach($r in $Regionals){$parents[(Get-RegionalParentDN $r.DN)]=$true}
    foreach($ou in $OUs){
        if(-not $parents.ContainsKey((Get-RegionalParentDN $ou.DistinguishedName))){continue}
        if($ou.Name -in @('Grupos','Departamentos','Computadores','Computador_Monitoramento','Servidores')){continue}
        if(@($Regionals|Where-Object{$_.DN -eq $ou.DistinguishedName -or $_.DN.EndsWith(','+$ou.DistinguishedName,[StringComparison]::OrdinalIgnoreCase)}).Count){continue}
        $ou
    }
}
function Test-KnownDelegation($Context,$Rule){
    if(-not $Context.Names.ContainsKey($Rule.SIDPrincipal)){return $false}
    $name=$Context.Names[$Rule.SIDPrincipal].Name
    if($Rule.Herdada){return $false}
    if($name -like 'GGS_Bloqueio_OU_*'){return $Rule.Tipo -eq 'Deny'}
    return ($name -like 'GGS_Suporte_*' -or $name -ieq 'GGS_Computadores_Dominio') -and $Rule.Tipo -eq 'Allow' -and
        $Rule.Direitos -match 'GenericAll|GenericWrite|WriteProperty|WriteDacl|WriteOwner|CreateChild|DeleteChild|ExtendedRight|\bDelete\b'
}
function Get-RegionalCommonRoot([object[]]$Regionals,[string]$DomainDN){
    if($Regionals.Count -lt 2){return $DomainDN}
    $ancestor=Get-RegionalParentDN $Regionals[0].DN
    while($ancestor -and $ancestor -ne $DomainDN){
        if(-not @($Regionals|Where-Object{-not $_.DN.EndsWith(','+$ancestor,[StringComparison]::OrdinalIgnoreCase)}).Count){return $ancestor}
        $ancestor=Get-RegionalParentDN $ancestor
    }
    return $DomainDN
}
function Find-RegionalAncestorGroups($Context,[string]$RegionalDN,[string]$Family,[object[]]$LocalRules,[string]$BoundaryDN,$Cache,$Sources){
    $parent=Get-RegionalParentDN $RegionalDN
    $inherited=@{};foreach($rule in $LocalRules){if($rule.Herdada){$inherited[$rule.SIDPrincipal]=$true}}
    while($parent -and $parent -ne $BoundaryDN -and $parent -ne $Context.DomainDN){
        if(-not $Cache.ContainsKey($parent)){
            $null=@(Get-ScopedOuAcl $Context $parent 'OU_SUPERIOR' $Cache)
        }
        $matches=@($Cache[$parent]|Where-Object{
            -not $_.Herdada -and $Context.Names.ContainsKey($_.SIDPrincipal) -and
            $(if($Family -eq 'suporte'){
                $_.Tipo -eq 'Allow' -and $inherited.ContainsKey($_.SIDPrincipal) -and $Context.Names[$_.SIDPrincipal].Name -like 'GGS_Suporte_*'
            }else{$_.Tipo -eq 'Deny' -and $Context.Names[$_.SIDPrincipal].Name -like 'GGS_Bloqueio_OU_*'})
        })
        if($matches.Count){
            foreach($sid in @($matches|Select-Object -ExpandProperty SIDPrincipal -Unique)){
                $Sources[$sid]=[pscustomobject]@{OU=$parent;Regras=@($Cache[$parent]|Where-Object{$_.SIDPrincipal -eq $sid -and -not $_.Herdada})}
                $Context.Names[$sid]
            }
            return
        }
        $parent=Get-RegionalParentDN $parent
    }
}

function Get-RegionalMembers($Context,$Group,[bool]$DirectOnly) {
    $before=$Context.Issues.Count
    if($DirectOnly){
        $source=@(Get-CachedMembers $Context $Group|Where-Object Origem -eq 'MEMBRO_DIRETO'|ForEach-Object{
            [pscustomobject]@{Nome=$_.Nome;Login=$_.Login;Tipo=$_.Tipo;Origem=$_.Origem;GrupoOrigem=$Group.Name;Caminho=$Group.Name;DN=$_.DN}
        })
        $partial=$Context.PartialGroups[$Group.DistinguishedName]
    }else{
        $source=@(Get-ExpandedMembers $Context $Group|Where-Object Tipo -eq 'user')
        $partial=$Context.MembershipIncomplete
    }
    $users=@{}
    $result=[Collections.Generic.List[object]]::new()
    foreach($r in $source){
        $status='Grupo (Enabled não se aplica)'
        if($r.Tipo -eq 'user'){
            if(-not $Context.Users.ContainsKey($r.DN)){
                $Context.Issues.Add([pscustomobject]@{Etapa='ESTADO_MEMBRO';Alvo=$r.DN;Codigo='USUARIO_NAO_LOCALIZADO_NO_CATALOGO'})
                $partial=$true;continue
            }
            $u=$Context.Users[$r.DN]
            if($null -eq $u.Enabled){
                $Context.Issues.Add([pscustomobject]@{Etapa='ESTADO_MEMBRO';Alvo=$r.DN;Codigo='ENABLED_NAO_INFORMADO'})
                $partial=$true;continue
            }
            if(-not $u.Enabled){continue}
            $status='Ativo (Enabled=True)'
        }elseif($r.Tipo -ne 'group'){$status='Estado não avaliado para este tipo'}
        if(-not $DirectOnly -and $users.ContainsKey($r.DN)){
            # Uma pessoa ativa por lista, mantendo visiveis suas associacoes.
            $saved=$users[$r.DN]
            $saved.GrupoOrigem=(@($saved.GrupoOrigem,$r.GrupoOrigem)|Sort-Object -Unique) -join ' / '
            $saved.Caminho=(@($saved.Caminho,$r.Caminho)|Sort-Object -Unique) -join ' / '
            $saved.Origem=(@($saved.Origem,$r.Origem)|Sort-Object -Unique) -join ' / '
            continue
        }
        $r|Add-Member -NotePropertyName Situacao -NotePropertyValue $status
        $r|Add-Member -NotePropertyName ModoMembros -NotePropertyValue $(if($DirectOnly){'DIRETOS_BLOQUEIO'}else{'USUARIOS_ATIVOS'})
        $result.Add($r);$users[$r.DN]=$r
    }
    [pscustomobject]@{Registros=@($result.ToArray()|Sort-Object Tipo,Nome,DN);Parcial=($partial -or $Context.Issues.Count -gt $before)}
}
function Get-RegionalHeader($Metadata,$Control) {
    if($Control.PSObject.Properties['ServidorLocal']){
        'Classificação: RESTRITA'
        'Domínio: '+$Metadata.Dominio
        'Servidor: '+$Control.ServidorLocal.Nome+' | IP: '+$Control.ServidorLocal.IP
        'Coletor: '+$Metadata.Coletor+' | Evidência: '+$Control.Titulo
        'Consulta: '+$(if($Control.ServidorLocal.ConsultadoEm){[DateTimeOffset]::Parse($Control.ServidorLocal.ConsultadoEm).ToString('dd/MM/yyyy HH:mm:ss zzz')}else{'Não concluída'})
        if($Control.ConsultaParcial){'ATENÇÃO: consulta indisponível ou parcial; conferir as falhas.'}
        return
    }
    if($Control.TipoEvidencia -eq 'acl-geral-permissoes'){
        foreach($line in @(Get-CompactEvidenceHeader $Metadata.Dominio $Control.GrupoDN $Metadata.Coletor $Metadata.ServidorConsultado $Control.Id $Control.ConsultaParcial $Metadata.IPServidorConsultado)){
            if($line.StartsWith('Grupo:')){'Alvo: '+$Control.GrupoDN+' | Permissões'}else{$line}
        }
        'Evidência: '+$Control.Titulo
        return
    }
    Get-CompactEvidenceHeader $Metadata.Dominio $Control.Grupo $Metadata.Coletor $Metadata.ServidorConsultado $Control.Id $Control.ConsultaParcial $Metadata.IPServidorConsultado
    'Evidência: '+$Control.Titulo
    'SIDGrupo: '+$Control.SIDGrupo
    # Listas compartilhadas tem contexto do grupo; nao ficam rotuladas com uma
    # regional diferente quando referenciadas por outra OU legitimamente atendida.
    if($Control.TipoEvidencia -notmatch 'membros'){'Regional: '+$Control.Regional}
}
function New-RegionalControl([string]$Id,[string]$Kind,[string]$Title,[string]$Regional,$Group,[object[]]$Data,[bool]$Partial) {
    [pscustomobject]@{Id=$Id;TipoEvidencia=$Kind;Titulo=$Title;Regional=$Regional;Grupo=$Group.Name;SIDGrupo=$Group.SID.Value;GrupoDN=$Group.DistinguishedName;
        Registros=$Data;Quantidade=$Data.Count;ConsultaParcial=$Partial;Capturas=@();FalhaCaptura=$null;ApresentacaoSolicitadaEm=$null;ReutilizadaDe=$null;EstimativaCapturas=$null}
}
function Add-GeneralAclControls($Context,[string[]]$Roots,$Cache,$Controls){
    $index=0
    foreach($dn in @($Roots|Sort-Object -Unique)){
        $index++
        $rules=@(Get-ScopedOuAcl $Context $dn 'OU_GERAL' $Cache)
        $partial=$Context.AclFailures.ContainsKey($dn) -and $Context.AclFailures[$dn]
        $name=if($dn -eq $Context.DomainDN){'ACL da raiz do domínio'}else{'ACL de '+([regex]::Match($dn,'^OU=((?:\\.|[^,])+)')).Groups[1].Value.Replace('\,',',')}
        $target=[pscustomobject]@{Name=$name;SID=[pscustomobject]@{Value='NAO_APLICAVEL'};DistinguishedName=$dn}
        $Controls.Add((New-RegionalControl ('ACL-GERAL-{0:D3}-permissoes' -f $index) 'acl-geral-permissoes' 'Visão geral de todas as entradas de permissão do alvo consultado' 'Visão geral das permissões' $target $rules $partial))
    }
}
function Add-GeneralDelegationControls($Context,[string[]]$Roots,$Cache,$Controls,$MemberCache,$CaptureCache){
    $computerGroups=@($Context.Catalog.Values|Where-Object Name -eq 'GGS_Computadores_Dominio')
    if(-not $Roots.Count -and -not $computerGroups.Count){return}
    if(-not $Roots.Count){$Roots=@($Context.DomainDN)}
    $rules=@(foreach($dn in $Roots){Get-ScopedOuAcl $Context $dn 'OU_GERAL' $Cache})
    $groupSids=@{};foreach($rule in $rules){if(Test-KnownDelegation $Context $rule){$groupSids[$rule.SIDPrincipal]=$true}}
    foreach($g in $computerGroups){$groupSids[$g.SID.Value]=$true}
    foreach($g in @($Context.Catalog.Values|Where-Object{$groupSids.ContainsKey($_.SID.Value)}|Sort-Object Name,DistinguishedName)){
        $sid=$g.SID.Value;$code='G-'+$sid;$block=$g.Name -like 'GGS_Bloqueio_OU_*';$computer=$g.Name -ieq 'GGS_Computadores_Dominio'
        $groupRules=@($rules|Where-Object SIDPrincipal -eq $sid)
        $partial=[bool]@($Roots|Where-Object{$Context.AclFailures.ContainsKey($_) -and $Context.AclFailures[$_]}).Count
        $target=(@($groupRules|Select-Object -ExpandProperty Alvo|Sort-Object -Unique) -join ' / ');if(-not $target){$target=$Roots -join ' / '}
        $details=[pscustomobject]@{Regional='Delegações gerais';Grupo=$g.Name;SIDGrupo=$sid;LocalizacaoGrupo=$g.DistinguishedName;RegionalVinculada=$null;Vinculo='Grupo identificado por delegação na OU comum ou pelo grupo de computadores do domínio.';OUReferenciaRegras=$target}
        $Controls.Add((New-RegionalControl ($code+'-vinculo') 'delegado-vinculo' 'Localização e vínculo do grupo delegado' 'Delegações gerais' $g @($details) $partial))
        if($computer){
            $direct=Get-RegionalMembers $Context $g $true
            foreach($row in $direct.Registros){$row.ModoMembros='DIRETOS_GRUPO'}
            $Controls.Add((New-RegionalControl ($code+'-diretos-membros') 'delegado-membros-diretos' 'Membros diretos do grupo de computadores do domínio' 'Delegações gerais' $g @($direct.Registros) $direct.Parcial))
        }
        $key=$(if($block){'bloqueio'}else{'suporte'})+'|'+$sid
        if(-not $MemberCache.ContainsKey($key)){$MemberCache[$key]=Get-RegionalMembers $Context $g $block}
        $members=$MemberCache[$key]
        $ctl=New-RegionalControl ($code+'-membros') 'delegado-membros' $(if($block){'Membros diretos do bloqueio'}else{'Usuários ativos do grupo delegado, incluindo grupos aninhados'}) 'Delegações gerais' $g @($members.Registros) $members.Parcial
        if($CaptureCache.ContainsKey($key)){$ctl.ReutilizadaDe=$CaptureCache[$key]}else{$CaptureCache[$key]=$ctl.Id}
        $Controls.Add($ctl)
        $Controls.Add((New-RegionalControl ($code+'-permissoes') 'delegado-permissoes' 'Permissões do grupo nos alvos gerais consultados' 'Delegações gerais' $g $groupRules $partial))
    }
}
function Get-RegionalCaptureEstimate($Metadata,$Control,[string]$DomainDN) {
    $width=120
    $head=@(foreach($line in @(Get-RegionalHeader $Metadata $Control)){Split-EvidenceText $line $width})
    $capacity=50-$head.Count-4
    if($Control.Registros.Count -and ($Control.Registros[0].PSObject.Properties['Direitos'] -or $Control.Registros[0].PSObject.Properties['Login'])){
        return @(Get-AuditTablePages $Control.Registros $width $capacity $DomainDN).Count
    }
    $blocks=@(Get-EvidenceBlocks $Control.Registros $width $DomainDN)
    return @(Get-EvidenceBlockPages $blocks $capacity).Count
}
function Invoke-RegionalCollection([string]$ServidorAD,[string]$PastaSaida,[bool]$Planejar=$false,[bool]$IncludeStandards=$false,[bool]$ExportReview=$false,[string]$ModoExecucao='Automatico',[ValidateSet('evidencias','xlsx','ambos')][string]$Saida='ambos',[bool]$SemInterface=$false,[bool]$FiltrarServidores=$false,[string[]]$ServidoresLocais=@()) {
    if($SemInterface){$Planejar=$true}
    $exportUsers=$ExportReview -and $Saida -ne 'evidencias'
    $exportDocument=$ExportReview -and $Saida -ne 'xlsx'
    $authorship=$null
    if($ExportReview){$authorship=Get-ReviewAuthorship ([Security.Principal.WindowsIdentity]::GetCurrent().Name) $ModoExecucao}
    $ctx=New-PilotContext;$ctx.Users=@{}
    $state=$null;$controls=[Collections.Generic.List[object]]::new();$memberCache=@{};$captureCache=@{};$ancestorCache=@{}
    $usersExport=$null;$usersTask=$null;$serversExport=@();$localReview=$null;$serverInventoryComplete=$false
    $optionalOmissions=[Collections.Generic.List[object]]::new()
    if(-not $PastaSaida){$PastaSaida=Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Piloto-AD-V2'}
    $runId=[guid]::NewGuid().ToString('N')
    $folder=Join-Path ([IO.Path]::GetFullPath($PastaSaida)) ((Get-Date -Format 'yyyyMMdd-HHmmss')+'-'+$runId.Substring(0,8))
    $shots=Join-Path $folder 'evidencias';$null=New-Item -ItemType Directory -Path $shots -Force
    $meta=[ordered]@{Versao='piloto-1.39';Id=$runId;Classificacao='RESTRITA';Modo='REGIONAIS';Inicio=(Get-Date).ToString('o');Dominio='NAO_CONSULTADO';ServidorConsultado='NAO_CONSULTADO';IPServidorConsultado='Não resolvido';Coletor=$env:COMPUTERNAME;
        Identidade=[Security.Principal.WindowsIdentity]::GetCurrent().Name;SomentePlanejamento=$Planejar;
        Escopo='Até cinco tipos de evidência por OU compatível, quando os grupos opcionais existem e têm vínculo: suporte/vínculo, usuários ativos do suporte, delegações do suporte, bloqueio/vínculo e membros diretos do bloqueio. Ausências opcionais são omitidas. Sem GPOs, ACLs de subpastas ou descoberta ampla de privilégios.'}
    if($IncludeStandards){$meta.Modo='AD_FOCADO';$meta.Escopo+=' Inclui grupos administrativos padrao: permissoes apenas na raiz/objeto do proprio grupo e seus membros, sem repetir as mesmas regras em todas as OUs.'}
    if($ExportReview){$meta.ModoExecucao=$authorship.Modo;$meta.ResponsavelElaboracao=$authorship.Responsavel;$meta.Solicitante=$authorship.Solicitante;$meta.ElaboracaoEm=$meta.Inicio}
    if($SemInterface){
        $meta.Modalidade='CONSULTA_ESTRUTURADA_SEM_INTERFACE';$meta.SomentePlanejamento=$false
        $meta.FusoHorario=[TimeZoneInfo]::Local.Id
        $meta.IPsColetor=@([Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()|Where-Object OperationalStatus -eq 'Up'|ForEach-Object{$_.GetIPProperties().UnicastAddresses}|Where-Object{$_.Address.AddressFamily -eq 'InterNetwork' -and -not [Net.IPAddress]::IsLoopback($_.Address)}|ForEach-Object{$_.Address.ToString()}|Sort-Object -Unique)
        $meta.IPColetor=if($meta.IPsColetor.Count){$meta.IPsColetor -join ', '}else{'Não resolvido'}
        $meta.OrigemIPColetor='INTERFACES_LOCAIS_ATIVAS_IPV4';$meta.OrigemIPServidorConsultado='RESOLUCAO_DNS_DO_DC'
    }
    Write-ReviewMetric 'start'
    try{
        $meta.InicioConsultas=(Get-Date).ToString('o')
        Write-ReviewStep 'AD_DOMAIN'
        Import-Module ActiveDirectory -ErrorAction Stop
        $initial=@{ErrorAction='Stop'};if($ServidorAD){$initial.Server=$ServidorAD}
        $domain=Get-ADDomain @initial
        if(-not $ServidorAD){$ServidorAD=$domain.PDCEmulator}
        $ctx.DomainDN=$domain.DistinguishedName;$ctx.DomainSID=$domain.DomainSID.Value;$ctx.Server=$ServidorAD;$ctx.DomainName=$domain.DNSRoot
        $meta.Dominio=$domain.DNSRoot;$meta.ServidorConsultado=$ServidorAD;$meta.IPServidorConsultado=Resolve-EvidenceDCAddress $ServidorAD
        $q=@{Server=$ServidorAD;ErrorAction='Stop'}
        Write-ReviewStep 'AD_DOMAIN' $ServidorAD 'completed'
        Write-Host 'Descobrindo regionais e grupos; nenhuma captura de subpastas sera gerada.' -ForegroundColor Cyan
        $root=$null
        if($Saida -ne 'xlsx'){
            Write-ReviewStep 'AD_SCHEMA'
            $root=Get-ADRootDSE @q;Initialize-AclNames $ctx $root
            Write-ReviewStep 'AD_SCHEMA' -Status 'completed'
        }
        Write-ReviewStep 'AD_GROUPS'
        foreach($g in @(Get-ADGroup -SearchBase $ctx.DomainDN -Filter * -Properties member @q)){$ctx.Catalog[$g.DistinguishedName]=$g;$ctx.Names[$g.SID.Value]=$g}
        Write-ReviewStep 'AD_GROUPS' -Status 'completed' -Current $ctx.Catalog.Count -Total $ctx.Catalog.Count
        Write-ReviewStep 'AD_USERS_STATE'
        try{
            # Uma consulta de estado, nao uma consulta individual por usuario.
            $userProperties=@('Enabled')
            if($exportUsers -and ($Saida -eq 'xlsx' -or $SemInterface)){$userProperties+=@('DisplayName','EmailAddress','Title','Department','LastLogonDate','whenCreated','primaryGroupID','SamAccountName')}
            foreach($u in @(Get-ADUser -SearchBase $ctx.DomainDN -Filter * -Properties $userProperties @q)){$ctx.Users[$u.DistinguishedName]=$u}
            Write-ReviewStep 'AD_USERS_STATE' -Status 'completed' -Current $ctx.Users.Count -Total $ctx.Users.Count
        }catch{Write-ReviewStep 'AD_USERS_STATE' -Status 'warning' -Failure $_;$ctx.Issues.Add([pscustomobject]@{Etapa='ESTADO_USUARIOS';Alvo=$meta.Dominio;Codigo=(Get-SafeError $_)})}
        if($exportUsers){
            try{
                if($Saida -eq 'ambos' -and -not $SemInterface){
                    $usersTask=Start-ReviewUsersExport $ctx $folder
                    $meta.ExportacaoUsuariosEmParalelo=$true
                    Write-Host 'Consulta completa do XLSX em outro PowerShell minimizado; preparando evidencias.' -ForegroundColor Cyan
                }else{
                    Write-ReviewStep 'AD_USERS_EXPORT'
                    $usersExport=Get-ReviewUsers $ctx
                    Write-ReviewStep 'AD_USERS_EXPORT' -Status 'completed'
                    if(@($ctx.Issues|Where-Object Etapa -eq 'ESTADO_USUARIOS').Count){$usersExport.Resumo.Estado='INCOMPLETO_CONSULTA_DE_USUARIOS_FALHOU'}
                }
            }catch{Write-ReviewStep 'AD_USERS_EXPORT' -Status 'warning' -Failure $_;$ctx.Issues.Add([pscustomobject]@{Etapa='EXPORTACAO_USUARIOS';Alvo=$meta.Dominio;Codigo=(Get-SafeError $_)})}
        }
        if($exportDocument){
            Write-ReviewStep 'AD_SERVERS'
            try{$serversExport=@(Get-ReviewServers $ctx);$serverInventoryComplete=$true;Write-ReviewStep 'AD_SERVERS' -Status 'completed' -Current $serversExport.Count -Total $serversExport.Count}catch{Write-ReviewStep 'AD_SERVERS' -Status 'warning' -Failure $_;$ctx.Issues.Add([pscustomobject]@{Etapa='INVENTARIO_SERVIDORES';Alvo=$meta.Dominio;Codigo=(Get-SafeError $_)})}
        }
        if($Saida -ne 'xlsx'){
        if($IncludeStandards){
            $specs=@(@{Code='DomainAdmins';SID=($ctx.DomainSID+'-512')},@{Code='Administrators';SID='S-1-5-32-544'},@{Code='AccountOperators';SID='S-1-5-32-548'},@{Code='ServerOperators';SID='S-1-5-32-549'},@{Code='BackupOperators';SID='S-1-5-32-551'},@{Code='PrintOperators';SID='S-1-5-32-550'})
            if($root.rootDomainNamingContext -eq $ctx.DomainDN){$specs+=@(@{Code='SchemaAdmins';SID=($ctx.DomainSID+'-518')},@{Code='EnterpriseAdmins';SID=($ctx.DomainSID+'-519')})}
            $globalTargets=[Collections.Generic.List[string]]::new();$before=$ctx.Issues.Count
            try{Add-PilotAcl $ctx (Get-ADObject -Identity $ctx.DomainDN -Properties nTSecurityDescriptor @q) 'DOMINIO';$globalTargets.Add($ctx.DomainDN)}
            catch{$ctx.Issues.Add([pscustomobject]@{Etapa='ACL_PADROES_RAIZ';Alvo=$ctx.DomainDN;Codigo=(Get-SafeError $_)})}
            $rootPartial=$ctx.Issues.Count -gt $before
            $ancestorCache[$ctx.DomainDN]=@($ctx.AclRows|Where-Object Alvo -eq $ctx.DomainDN);$ctx.AclFailures[$ctx.DomainDN]=$rootPartial
            foreach($spec in $specs){
                Write-ReviewStep 'AD_STANDARD_GROUP' $spec.Code
                try{
                    $g=Get-ADGroup -Identity $spec.SID -Properties nTSecurityDescriptor @q
                    $before=$ctx.Issues.Count;Add-PilotAcl $ctx $g 'GRUPO';$globalTargets.Add($g.DistinguishedName)
                    $partial=$rootPartial -or $ctx.Issues.Count -gt $before
                    $sids=Get-ParentGroupSids $ctx $g.SID.Value
                    $rules=@($ctx.AclRows|Where-Object{($_.Alvo -eq $ctx.DomainDN -or $_.Alvo -eq $g.DistinguishedName) -and $sids.ContainsKey($_.SIDPrincipal)})
                    $controls.Add((New-RegionalControl ($spec.Code+'-permissoes') 'padrao-permissoes' 'Permissões do grupo padrão na raiz/objeto do grupo' 'Bloco geral do domínio' $g $rules $partial))
                    $members=@(Get-ExpandedMembers $ctx $g)
                    $controls.Add((New-RegionalControl ($spec.Code+'-membros') 'padrao-membros' 'Membros do grupo administrativo padrão (sem filtro de ativos)' 'Bloco geral do domínio' $g $members $ctx.MembershipIncomplete))
                    Write-ReviewStep 'AD_STANDARD_GROUP' $spec.Code 'completed'
                }catch{Write-ReviewStep 'AD_STANDARD_GROUP' $spec.Code 'warning' -Failure $_;$ctx.Issues.Add([pscustomobject]@{Etapa='GRUPO_PADRAO';Alvo=$spec.Code;Codigo=(Get-SafeError $_)})}
            }
            $meta.AlvosGlobaisACLConsultados=@($globalTargets.ToArray()|Sort-Object -Unique)
        }
        Write-ReviewStep 'AD_REGIONAL_DISCOVERY'
        $optionalGroups=@($ctx.Catalog.Values|Where-Object{$_.Name -like 'GGS_Suporte_*' -or $_.Name -like 'GGS_Bloqueio_OU_*' -or $_.Name -ieq 'GGS_Computadores_Dominio'})
        $meta.QuantidadeGruposOpcionais=$optionalGroups.Count
        $ous=@()
        if($optionalGroups.Count){$ous=@(Get-ADOrganizationalUnit -SearchBase $ctx.DomainDN -SearchScope Subtree -Filter * @q)}
        $regionals=@(Get-DiscoveredRegionals $ous)
        if(-not $regionals.Count){
            $reason=if(-not $optionalGroups.Count){'SEM_GRUPOS_SUPORTE_OU_BLOQUEIO'}else{'SEM_ESTRUTURA_REGIONAL_COMPATIVEL'}
            $optionalOmissions.Add([pscustomobject]@{Alvo=$meta.Dominio;Familia='REGIONAIS';Motivo=$reason})
        }
        # A OU comum é lida uma vez para os grupos gerais; OUs irmãs só entram
        # nas capturas quando possuem delegações explícitas das famílias conhecidas.
        $boundary=Get-RegionalCommonRoot $regionals $ctx.DomainDN
        if($regionals.Count -eq 1){$boundary=Get-RegionalParentDN $regionals[0].DN}
        $meta.LimiteBuscaOUSuperior=$boundary
        $roots=@($ous|Where-Object DistinguishedName -eq $boundary|Select-Object -ExpandProperty DistinguishedName)
        if(($boundary -eq $ctx.DomainDN -and $optionalGroups.Count) -or (-not $roots.Count -and @($optionalGroups|Where-Object Name -eq 'GGS_Computadores_Dominio').Count)){$roots=@($ctx.DomainDN)}
        Add-GeneralDelegationControls $ctx $roots $ancestorCache $controls $memberCache $captureCache
        if($IncludeStandards){
            $overviewRoots=if($roots.Count){@($roots)}else{@($ctx.DomainDN)}
            Add-GeneralAclControls $ctx $overviewRoots $ancestorCache $controls
            $meta.AlvosVisaoGeralACL=@($overviewRoots)
        }
        $supplemental=[Collections.Generic.List[object]]::new()
        foreach($candidate in @(Get-SupplementalOuCandidates $ous $regionals)){
            $candidateRules=@(Get-ScopedOuAcl $ctx $candidate.DistinguishedName 'OU_COMPLEMENTAR' $ancestorCache)
            if(@($candidateRules|Where-Object{Test-KnownDelegation $ctx $_}).Count){
                $supplemental.Add([pscustomobject]@{Nome=$candidate.Name;DN=$candidate.DistinguishedName;Regra='Delegação explícita de família conhecida em OU irmã';Observacao='OU incluída sem exigir estrutura completa de subpastas'})
            }
        }
        $regionals=@(@($regionals)+@($supplemental.ToArray())|Sort-Object DN -Unique)
        $meta.OUsComplementares=@($supplemental.ToArray()|Select-Object Nome,DN)
        $meta.RegionaisDescobertas=@($regionals|Select-Object Nome,DN)
        $meta.AlvosGeraisConsultados=$roots
        $locations=@{}
        foreach($g in $ctx.Catalog.Values){
            $nearest=@($regionals|Where-Object{$g.DistinguishedName.EndsWith(','+$_.DN,[StringComparison]::OrdinalIgnoreCase)}|Sort-Object {$_.DN.Length} -Descending|Select-Object -First 1)
            if($nearest.Count){$locations[$g.SID.Value]=$nearest[0].DN}
        }
        $alvos=[Collections.Generic.List[string]]::new();$index=0
        Write-ReviewStep 'AD_REGIONAL_DISCOVERY' -Status 'completed' -Current $regionals.Count -Total $regionals.Count
        foreach($regional in $regionals){
            $index++;$regionalDn=$regional.DN;$regionalCode='R{0:D4}' -f $index
            Write-ReviewStep 'AD_REGIONAL' $regional.Nome -Current $index -Total $regionals.Count
            $before=$ctx.Issues.Count
            $localRules=@(Get-ScopedOuAcl $ctx $regionalDn 'OU_REGIONAL' $ancestorCache);$alvos.Add($regionalDn)
            $aclPartial=$ctx.AclFailures.ContainsKey($regionalDn) -and $ctx.AclFailures[$regionalDn]
            $explicit=@{};foreach($rule in $localRules){if(-not $rule.Herdada){$explicit[$rule.SIDPrincipal]=$true}}
            $candidates=@($ctx.Catalog.Values|Where-Object{
                ($_.Name -like 'GGS_Suporte_*' -or $_.Name -like 'GGS_Bloqueio_OU_*') -and
                (($locations.ContainsKey($_.SID.Value) -and $locations[$_.SID.Value] -eq $regionalDn) -or $explicit.ContainsKey($_.SID.Value))
            }|Sort-Object Name,DistinguishedName)
            $supportNames=@($candidates|Where-Object Name -like 'GGS_Suporte_*'|Select-Object -ExpandProperty Name)
            $sources=@{}
            foreach($family in @('suporte','bloqueio')){
                $pattern=if($family -eq 'suporte'){'GGS_Suporte_*'}else{'GGS_Bloqueio_OU_*'}
                if(-not @($optionalGroups|Where-Object Name -like $pattern).Count){
                    $optionalOmissions.Add([pscustomobject]@{Alvo=$regionalDn;Familia=$family;Motivo='SEM_GRUPOS_DESTA_FAMILIA_NO_DOMINIO'})
                    continue
                }
                $beforeFamily=$ctx.Issues.Count
                $groups=@($candidates|Where-Object{$_.Name -like $(if($family -eq 'suporte'){'GGS_Suporte_*'}else{'GGS_Bloqueio_OU_*'})})
                if(-not $groups.Count){$groups=@(Find-RegionalAncestorGroups $ctx $regionalDn $family $localRules $boundary $ancestorCache $sources|Sort-Object Name,DistinguishedName)}
                if($family -eq 'suporte'){$supportNames=@($groups|Select-Object -ExpandProperty Name)}
                if(-not $groups.Count){
                    # Ausência opcional não cria prints nem controles fictícios.
                    # Erros de leitura continuam em Issues e na evidência de falhas.
                    $reason=if($aclPartial -or $ctx.Issues.Count -gt $beforeFamily){'VINCULO_NAO_CONFIRMADO_COM_FALHA_DE_LEITURA'}else{'SEM_GRUPO_VINCULADO_NESTA_REGIONAL'}
                    $optionalOmissions.Add([pscustomobject]@{Alvo=$regionalDn;Familia=$family;Motivo=$reason})
                    continue
                }
                foreach($g in $groups){
                    $sid=$g.SID.Value;$code=$regionalCode+'-'+$sid+'-'+$family
                    $rules=@($localRules|Where-Object SIDPrincipal -eq $sid|Sort-Object Tipo,Direitos,Heranca,TipoObjeto,TipoObjetoHerdado)
                    $binding=if($locations.ContainsKey($sid) -and $locations[$sid] -eq $regionalDn){'Grupo localizado nesta regional'}else{'Grupo localizado fora desta OU; vínculo pela delegação explícita nesta regional'}
                    $ruleTarget=$regionalDn
                    if($sources.ContainsKey($sid)){
                        $rules=@($sources[$sid].Regras);$ruleTarget=$sources[$sid].OU
                        $binding=if($family -eq 'suporte'){'Delegação herdada de OU superior; evidência mostra a origem da delegação'}else{'Bloqueio de visibilidade na OU superior; não é uma ACE direta na OU filha'}
                    }
                    $linkedRegional=if(-not $sources.ContainsKey($sid)){$regionalDn}else{$null}
                    $details=[ordered]@{Regional=$regionalDn;Grupo=$g.Name;SIDGrupo=$sid;LocalizacaoGrupo=$g.DistinguishedName;RegionalVinculada=$linkedRegional;Vinculo=$binding;OUReferenciaRegras=$ruleTarget;RegrasNoAlvo=$rules.Count}
                    if($family -eq 'suporte'){
                        $details.SuportesVinculados=$supportNames -join ', '
                        $details.SuportesHerdadosNoAlvo=(@($localRules|Where-Object{$_.Herdada -and $_.Principal -like 'GGS_Suporte_*'}|Select-Object -ExpandProperty Principal -Unique) -join ', ')
                        $details.Alcance='Evidência do vínculo/delegação na OU de referência; não calcula exclusividade efetiva ou todos os caminhos de acesso.'
                    }else{
                        $deny=@($rules|Where-Object Tipo -eq 'Deny')
                        $details.RegrasDenyNoAlvo=$deny.Count
                        $details.Bloqueio=(@($deny|ForEach-Object{'Direitos: '+$_.Direitos+"`nHerança: "+$_.Heranca+"`nEspecífica: "+$_.PermissaoEspecifica+"`nAplicação: "+$_.Aplicacao}) -join "`n`n")
                    }
                    $bindingPartial=$aclPartial
                    if($family -eq 'bloqueio' -and $details.RegrasDenyNoAlvo -eq 0){
                        $bindingPartial=$true;$ctx.Issues.Add([pscustomobject]@{Etapa='BLOQUEIO_REGIONAL';Alvo=$g.DistinguishedName;Codigo='SEM_REGRA_DENY_DO_GRUPO_NA_OU_REFERENCIA'})
                    }
                    $controls.Add((New-RegionalControl ($code+'-vinculo') ($family+'-vinculo') ('Vínculo do grupo de '+$family+' com a regional') $regionalDn $g @([pscustomobject]$details) $bindingPartial))
                    $cacheKey=$family+'|'+$sid
                    if(-not $memberCache.ContainsKey($cacheKey)){$memberCache[$cacheKey]=Get-RegionalMembers $ctx $g ($family -eq 'bloqueio')}
                    $members=$memberCache[$cacheKey]
                    $title=if($family -eq 'suporte'){'Usuários ativos do grupo de suporte (Enabled=True)'}else{'Membros diretos do grupo de bloqueio; grupos não são expandidos'}
                    $ctl=New-RegionalControl ($code+'-membros') ($family+'-membros') $title $regionalDn $g @($members.Registros) $members.Parcial
                    if($captureCache.ContainsKey($cacheKey)){$ctl.ReutilizadaDe=$captureCache[$cacheKey]}else{$captureCache[$cacheKey]=$ctl.Id}
                    $controls.Add($ctl)
                    if($family -eq 'suporte'){
                        $partial=$aclPartial
                        if(-not $rules.Count){$partial=$true;$ctx.Issues.Add([pscustomobject]@{Etapa='DELEGACAO_REGIONAL';Alvo=$g.DistinguishedName;Codigo='SEM_REGRA_DO_GRUPO_NESTA_OU'})}
                        $controls.Add((New-RegionalControl ($code+'-delegacoes') 'suporte-delegacoes' 'Permissões delegadas ao suporte na OU de referência da regional' $regionalDn $g $rules $partial))
                    }
                }
            }
            if($IncludeStandards -and @($supplemental|Where-Object DN -eq $regionalDn).Count){
                $adminSid=$ctx.DomainSID+'-512'
                if($ctx.Names.ContainsKey($adminSid)){
                    $admin=$ctx.Names[$adminSid];$adminSids=Get-ParentGroupSids $ctx $adminSid
                    $adminRules=@($localRules|Where-Object{$adminSids.ContainsKey($_.SIDPrincipal)})
                    $controls.Add((New-RegionalControl ($regionalCode+'-DomainAdmins-permissoes') 'complementar-padrao-permissoes' 'Permissões de Domain Admins na OU complementar' $regionalDn $admin $adminRules $aclPartial))
                }
            }
        }
        Write-ReviewStep 'AD_REGIONAL' -Status 'completed' -Current $index -Total $regionals.Count
        if($exportDocument -and -not $SemInterface -and $serverInventoryComplete){
            $localReview=Add-LocalServerControls $ctx $serversExport $controls $PastaSaida $Planejar $FiltrarServidores $ServidoresLocais
            $meta.EscopoServidoresLocais=if($FiltrarServidores){@($ServidoresLocais)}else{'TODOS_DO_INVENTARIO'}
            foreach($warning in $localReview.Avisos){$ctx.Issues.Add($warning)}
            $meta.Escopo+=' Inclui usuários locais e membros diretos de Administradores dos servidores membros ativos; GPO verificada apenas como cobertura informativa.'
        }
        $meta.AlvosACLConsultados=@($alvos.ToArray());$meta.QuantidadeRegionais=$regionals.Count
        $meta.AlvosSuperioresACLConsultados=@($ancestorCache.Keys|Where-Object{$_ -ne $ctx.DomainDN -and $_ -notin $regionals.DN}|Sort-Object)
        $meta.TiposEvidencia=@($controls|Select-Object -ExpandProperty TipoEvidencia -Unique|Sort-Object)
        Write-ReviewStep 'AD_CAPTURE_PLAN'
        foreach($ctl in $controls){$ctl.EstimativaCapturas=if($SemInterface -or $ctl.ReutilizadaDe){0}else{Get-RegionalCaptureEstimate $meta $ctl $ctx.DomainDN}}
        Write-ReviewStep 'AD_CAPTURE_PLAN' -Status 'completed' -Current $controls.Count -Total $controls.Count
        $meta.EstimativaCapturas=if($controls.Count){($controls|Measure-Object -Property EstimativaCapturas -Sum).Sum}else{0}
        $meta.EstimativaResolucao='120 colunas / 50 linhas; capturas reais podem variar conforme console/dados. Sem limite que descarte registros.'
        $meta.QuantidadeControles=$controls.Count
        $script:ReviewCaptureDone=0
        $script:ReviewCaptureExpected=[int]$meta.EstimativaCapturas
        Write-ReviewMetric 'scope' -Count $regionals.Count
        Write-Host ('Plano: {0} regionais, {1} evidencias, aproximadamente {2} capturas; listas compartilhadas reaproveitadas.' -f $regionals.Count,$controls.Count,$meta.EstimativaCapturas) -ForegroundColor Green
        if(-not $Planejar -and $controls.Count){
            $desktopReady=$false
            Write-ReviewStep 'AD_DESKTOP'
            try{$state=Initialize-EvidenceDesktop;if(-not $state){throw 'CAPTURA_INDISPONIVEL_SEM_DESKTOP_VALIDADO'};$desktopReady=$true}catch{
                Write-ReviewStep 'AD_DESKTOP' -Status 'warning' -Failure $_
                $state=$_.Exception.Data['EvidenceDesktopState']
                $visualCode=Get-SafeError $_
                $ctx.Issues.Add([pscustomobject]@{Etapa='PREPARACAO_VISUAL';Alvo=$meta.Coletor;Codigo=$visualCode})
                Write-Warning ('Capturas NAO iniciadas. Falha na preparacao visual: '+$visualCode)
            }
            if($desktopReady){Write-ReviewStep 'AD_DESKTOP' -Status 'completed'}
            $done=@{};$captureIndex=0
            foreach($ctl in $controls){
                $captureIndex++
                if(-not $desktopReady){$ctl.FalhaCaptura='PREPARACAO_VISUAL_NAO_CONCLUIDA';continue}
                if($ctl.ReutilizadaDe){
                    $original=$done[$ctl.ReutilizadaDe]
                    $ctl.Capturas=@($original.Capturas);$ctl.FalhaCaptura=$original.FalhaCaptura;$ctl.ApresentacaoSolicitadaEm=$original.ApresentacaoSolicitadaEm
                    $done[$ctl.Id]=$ctl;continue
                }
                $ctl.ApresentacaoSolicitadaEm=(Get-Date).ToString('o')
                Write-ReviewStep 'AD_CAPTURE' $ctl.Id -Current $captureIndex -Total $controls.Count
                $captureWatch=[Diagnostics.Stopwatch]::StartNew()
                try{$ctl.Capturas=@(Write-Evidence $state $shots $ctl.Id @(Get-RegionalHeader $meta $ctl) $ctl.Registros $ctx.DomainDN)}
                catch{Write-ReviewStep 'AD_CAPTURE' $ctl.Id 'warning' -Current $captureIndex -Total $controls.Count -Failure $_;$ctl.Capturas=@(Get-PartialEvidenceImages $_);$ctl.FalhaCaptura=Get-SafeError $_;$ctx.Issues.Add([pscustomobject]@{Etapa='CAPTURA';Alvo=$ctl.Id;Codigo=$ctl.FalhaCaptura})}
                if(-not $ctl.FalhaCaptura){Write-ReviewStep 'AD_CAPTURE' $ctl.Id 'completed' -Current $captureIndex -Total $controls.Count}
                if($ctl.Regional -in @($regionals.DN)){Write-ReviewMetric 'region_time' -Seconds $captureWatch.Elapsed.TotalSeconds}
                $done[$ctl.Id]=$ctl
            }
        }
        }
    }catch{$ctx.Issues.Add([pscustomobject]@{Etapa='COLETA_REGIONAL';Alvo=$meta.Dominio;Codigo=(Get-SafeError $_)})}
    finally{
        if(-not $Planejar){
            foreach($ctl in $controls){
                if(-not $ctl.Capturas.Count -and -not $ctl.FalhaCaptura){
                    $ctl.FalhaCaptura='EVIDENCIA_NAO_CAPTURADA_OU_COLETA_INTERROMPIDA'
                    $ctx.Issues.Add([pscustomobject]@{Etapa='CAPTURA';Alvo=$ctl.Id;Codigo=$ctl.FalhaCaptura})
                }
            }
        }
        if($ctx.Issues.Count){
            $failureGroup=[pscustomobject]@{Name='Falhas da coleta regional';SID=[pscustomobject]@{Value='NAO_APLICAVEL'};DistinguishedName='NAO_APLICAVEL'}
            $failure=New-RegionalControl 'falhas' 'falhas' 'Falhas e limitações desta coleta' 'NAO_APLICAVEL' $failureGroup @($ctx.Issues.ToArray()) $true
            if(-not $Planejar -and $state){
                $failure.ApresentacaoSolicitadaEm=(Get-Date).ToString('o')
                try{$failure.Capturas=@(Write-Evidence $state $shots 'falhas' @(Get-CompactEvidenceHeader $meta.Dominio $failure.Grupo $meta.Coletor $meta.ServidorConsultado 'falhas' $true $meta.IPServidorConsultado) $failure.Registros $ctx.DomainDN)}
                catch{$failure.Capturas=@(Get-PartialEvidenceImages $_);$failure.FalhaCaptura=Get-SafeError $_}
            }elseif(-not $Planejar){
                $failure.FalhaCaptura='CAPTURA_INDISPONIVEL_SEM_DESKTOP_VALIDADO'
            }
            $controls.Add($failure)
        }
        Write-ReviewMetric $(if($ctx.Issues.Count){'failed'}else{'finish'})
        $meta.Fim=(Get-Date).ToString('o');$meta.TotalFalhas=$ctx.Issues.Count
        $meta.OmissoesOpcionais=@($optionalOmissions.ToArray())
        $meta.QuantidadeControles=$controls.Count
        $meta.TotalImagens=@(Get-ChildItem -LiteralPath $shots -Filter '*.png' -File).Count
        $meta.Resultado=if($Planejar){'PLANEJAMENTO_SEM_CAPTURAS'}elseif($ctx.Issues.Count){'COLETA_REGIONAL_COM_FALHAS_OU_LIMITACOES'}else{'COLETA_CONCLUIDA_NO_ESCOPO_REGIONAL'}
        if($SemInterface){
            $meta.FimConsultas=$meta.Fim
            $meta.Resultado=if($ctx.Issues.Count){'CONSULTA_ESTRUTURADA_COM_PENDENCIAS'}else{'CONSULTA_ESTRUTURADA_CONCLUIDA_NO_ESCOPO'}
            $meta.EstimativaResolucao='NAO_APLICAVEL_SEM_INTERFACE'
        }
        $result=[ordered]@{Execucao=$meta;Controles=@($controls.ToArray());Falhas=@($ctx.Issues.ToArray())}
        if($ExportReview){
            if($exportUsers){$result.ExportacaoUsuarios=$usersExport}
            if($exportDocument){$result.InventarioServidores=$serversExport}
            $result.Documento=[pscustomobject]@{Estado='PENDENTE_MONTAGEM';ColetaLocalServidores=$(if($localReview){$localReview.Estado}else{'NAO_SOLICITADA'})}
            if($localReview){$result.ColetaServidoresLocais=$localReview}
        }
        Write-ReviewStep 'AD_SAVE'
        $result|ConvertTo-Json -Depth 18|Set-Content -LiteralPath (Join-Path $folder 'Coleta-Piloto.json') -Encoding UTF8
        Write-ReviewStep 'AD_SAVE' -Status 'completed'
        $desktopClosed=$true
        try{if(-not $SemInterface -and -not (Close-EvidenceDesktop $state)){throw 'ENCERRAMENTO_INCOMPLETO'}}catch{
            $desktopClosed=$false
            $meta.AvisosFinalizacao=@('JANELAS_NAO_CONFIRMADAS')
            Write-Warning 'Coleta preservada; fechamento das janelas nao confirmado. Nao e necessario repetir as capturas.'
            Write-ReviewMetric 'finalization_warning'
            $result|ConvertTo-Json -Depth 18|Set-Content -LiteralPath (Join-Path $folder 'Coleta-Piloto.json') -Encoding UTF8
        }
        # Nenhuma captura depois deste marco; as demais areas podem usar a tela.
        if($desktopClosed -and -not $Planejar -and $env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE){
            Set-Content -LiteralPath ($env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE+'.desktop-released') -Value 'OK' -Encoding ASCII
        }
        if($null -ne $usersTask){
            try{
                if($Planejar){
                    Write-Host 'Planejamento sem capturas. Aguardando a consulta completa do XLSX.' -ForegroundColor Cyan
                }elseif($meta.TotalImagens -eq 0 -and $meta.EstimativaCapturas -gt 0){
                    Write-Warning 'NENHUMA captura foi concluida. O AD permanece com falha; aguardando apenas a consulta do XLSX.'
                }elseif($ctx.Issues.Count){
                    Write-Warning ('Etapa visual encerrada com pendencias; imagens salvas: '+$meta.TotalImagens+'. Aguardando a consulta do XLSX.')
                }else{
                    Write-Host ('Capturas concluidas; imagens salvas: '+$meta.TotalImagens+'. Aguardando a consulta completa do XLSX.') -ForegroundColor Cyan
                }
                Write-ReviewStep 'AD_USERS_EXPORT'
                $completed=Complete-ReviewUsersExport $usersTask
                Write-ReviewStep 'AD_USERS_EXPORT' -Status 'completed'
                $usersExport=$completed.Exportacao
                foreach($issue in $completed.Falhas){$ctx.Issues.Add($issue)}
            }catch{$ctx.Issues.Add([pscustomobject]@{Etapa='EXPORTACAO_USUARIOS';Alvo=$meta.Dominio;Codigo=(Get-SafeError $_)})}
            $meta.Fim=(Get-Date).ToString('o');$meta.TotalFalhas=$ctx.Issues.Count
            if($ctx.Issues.Count -and -not $Planejar){$meta.Resultado='COLETA_REGIONAL_COM_FALHAS_OU_LIMITACOES'}
            $result.Falhas=@($ctx.Issues.ToArray());$result.ExportacaoUsuarios=$usersExport
            $result|ConvertTo-Json -Depth 18|Set-Content -LiteralPath (Join-Path $folder 'Coleta-Piloto.json') -Encoding UTF8
        }
        @('Classificacao: RESTRITA',('Resultado: '+$meta.Resultado),('Regionais: '+$(if($meta.Contains('QuantidadeRegionais')){$meta.QuantidadeRegionais}else{'NAO_CONCLUIDO'})),('Controles: '+$controls.Count),('Estimativa de capturas: '+$(if($meta.Contains('EstimativaCapturas')){$meta.EstimativaCapturas}else{'NAO_CONCLUIDO'})),('Imagens: '+$meta.TotalImagens),('Falhas/limitacoes: '+$meta.TotalFalhas),('Pasta: '+$folder))|Set-Content -LiteralPath (Join-Path $folder 'Resumo.txt') -Encoding UTF8
        Write-Host ('Resultados: '+$folder)
    }
    if($ExportReview){return $folder}
}
