<# Piloto independente: consultas reais e screenshots do monitor. Nao altera AD. #>
[CmdletBinding()]
param(
    [string]$ServidorAD='',
    [string]$PastaSaida='',
    [switch]$TodosPadroes,
    [switch]$ColetaDominio,
    [switch]$ColetaRegionais,
    [switch]$Planejar,
    [ValidateRange(0,2000)][int]$LimiteOUs=5,
    [ValidateRange(0,1000)][int]$LimiteGPOs=3
)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Tela-Evidencia.ps1')
. (Join-Path $PSScriptRoot 'Descoberta-Dominio.ps1')
. (Join-Path $PSScriptRoot 'Tabelas-Evidencia.ps1')
. (Join-Path $PSScriptRoot 'Coleta-Regionais.ps1')
. (Join-Path $PSScriptRoot 'Exportacao-AD.ps1')
. (Join-Path $PSScriptRoot 'Coleta-ServidoresLocais.ps1')

function Get-SafeError($ErrorRecord) {
    $known=@('AREA_CONSOLE_INSUFICIENTE','CONSOLE_CLASSICO_NAO_VISIVEL_USE_INICIAR_PILOTO_CMD',
        'BARRA_TAREFAS_OCULTA_OU_SESSAO_SEM_DESKTOP','FECHE_CONFIGURACOES_ABERTAS_ANTES_DO_PILOTO',
        'TELA_SISTEMA_NAO_IDENTIFICADA','RESOLUCAO_INSUFICIENTE_SISTEMA_E_CONSOLE','JANELAS_NAO_POSICIONADAS_SISTEMA_E_CONSOLE','PREPARACAO_VISUAL_NAO_CONFIRMADA','JANELA_MUDOU_DE_MONITOR',
        'GEOMETRIA_DAS_JANELAS_NAO_DISPONIVEL','JANELA_SISTEMA_NAO_MAXIMIZADA_NO_MONITOR','CONSOLE_NAO_POSICIONADO_NO_MONITOR','FOCO_DO_CONSOLE_NAO_CONFIRMADO',
        'ATALHO_DE_JANELA_NAO_ENVIADO',
        'FOCO_DA_JANELA_SISTEMA_NAO_CONFIRMADO',
        'BARRA_TAREFAS_NAO_VISIVEL','OUTRA_JANELA_EM_PRIMEIRO_PLANO','INFORMACOES_SISTEMA_FECHADAS',
        'CAPTURA_INDISPONIVEL_SEM_DESKTOP_VALIDADO','CONSOLE_ESTREITO_DEMAIS','ACL_AUSENTE','CAPTURA_UNIFORME_SESSAO_INDISPONIVEL','REGIONAIS_NAO_IDENTIFICADAS')
    $known+=@('CAPTURE_PATH_TOO_LONG')
    $exception=$ErrorRecord.Exception;$operation=''
    for($depth=0;$null -ne $exception -and $depth -lt 8;$depth++){
        if($exception.Message -in $known){return $exception.Message}
        $innerType=$exception.GetType().Name
        if($innerType -eq 'PathTooLongException'){return 'CAPTURE_PATH_TOO_LONG'}
        if($innerType -match 'Unauthorized|Security|AccessDenied'){return 'ACESSO_NEGADO'}
        if($exception.Data.Contains('EvidenceOperation')){$operation=[string]$exception.Data['EvidenceOperation']}
        $exception=$exception.InnerException
    }
    if($operation -eq 'SAVE_PNG'){return 'CAPTURE_FILE_WRITE_FAILED'}
    if($operation -eq 'COPY_SCREEN'){return 'CAPTURE_SCREEN_READ_FAILED'}
    $type=$ErrorRecord.Exception.GetType().Name
    if ($type -match 'Unauthorized|Security|AccessDenied') { return 'ACESSO_NEGADO' }
    if ($type -match 'IdentityNotFound|ItemNotFound') { return 'OBJETO_NAO_ENCONTRADO' }
    if ($type -match 'ServerDown|Timeout|Socket') { return 'SERVIDOR_INDISPONIVEL_OU_TIMEOUT' }
    return ('FALHA_'+$type)
}
function New-PilotContext {
    @{DomainDN='';Cache=@{};PartialGroups=@{};MembershipIncomplete=$false;Issues=[Collections.Generic.List[object]]::new();Names=@{};Catalog=@{};RightNames=@{};SchemaNames=@{};AclBySid=@{};AclRows=[Collections.Generic.List[object]]::new();AclFailures=@{}}
}
function Get-PrimaryMembers($Context,$Group) {
    if (-not $Group.SID.Value.StartsWith($Context.DomainSID+'-')) { return @() }
    $rid=[int]($Group.SID.Value.Split('-')[-1])
    # Uma busca por grupo, nao uma consulta por pessoa. Inclui usuarios/computadores.
    @(Get-ADObject -LDAPFilter "(&(objectClass=user)(primaryGroupID=$rid))" -SearchBase $Context.DomainDN -Server $Context.Server -Properties sAMAccountName,objectSID -ErrorAction Stop)
}
function Get-CachedMembers($Context,$Group) {
    $key=$Group.DistinguishedName
    if ($Context.Cache.ContainsKey($key)) { return $Context.Cache[$key] }
    $items=[Collections.Generic.List[object]]::new()
    $errorsBefore=$Context.Issues.Count
    $seen=@{}
    try {
        foreach ($m in @(Get-ADGroupMember -Identity $key -Server $Context.Server -ErrorAction Stop)) {
            $seen[$m.DistinguishedName]=$true
            $items.Add([pscustomobject]@{Nome=$m.Name;Login=$m.SamAccountName;Tipo=[string]$m.ObjectClass;DN=$m.DistinguishedName;Origem='MEMBRO_DIRETO'})
        }
    } catch { $Context.Issues.Add([pscustomobject]@{Etapa='MEMBROS_DIRETOS';Alvo=$key;Codigo=(Get-SafeError $_)}) }
    try {
        foreach ($m in @(Get-PrimaryMembers $Context $Group)) {
            if (-not $seen.ContainsKey($m.DistinguishedName)) {
                $items.Add([pscustomobject]@{Nome=$m.Name;Login=$m.sAMAccountName;Tipo=[string]$m.ObjectClass;DN=$m.DistinguishedName;Origem='GRUPO_PRIMARIO'})
            }
        }
    } catch { $Context.Issues.Add([pscustomobject]@{Etapa='MEMBROS_GRUPO_PRIMARIO';Alvo=$key;Codigo=(Get-SafeError $_)}) }
    $result=@($items | Sort-Object Tipo,Nome,DN)
    $Context.Cache[$key]=$result
    $Context.PartialGroups[$key]=($Context.Issues.Count -gt $errorsBefore)
    return $result
}
function Get-ExpandedMembers($Context,$RootGroup) {
    $Context.MembershipIncomplete=$false
    $queue=[Collections.Generic.Queue[object]]::new()
    $queue.Enqueue([pscustomobject]@{Grupo=$RootGroup;Caminho=$RootGroup.Name})
    $seen=@{};$rows=[Collections.Generic.List[object]]::new()
    while ($queue.Count) {
        $node=$queue.Dequeue();$key=$node.Grupo.DistinguishedName
        if ($seen.ContainsKey($key)) { continue };$seen[$key]=$true
        if ($seen.Count -gt 200) { $Context.MembershipIncomplete=$true;$Context.Issues.Add([pscustomobject]@{Etapa='EXPANSAO';Alvo=$RootGroup.Name;Codigo='LIMITE_200_GRUPOS'});break }
        foreach ($member in @(Get-CachedMembers $Context $node.Grupo)) {
            $rows.Add([pscustomobject]@{Nome=$member.Nome;Login=$member.Login;Tipo=$member.Tipo;Origem=$member.Origem;GrupoOrigem=$node.Grupo.Name;Caminho=$node.Caminho;DN=$member.DN})
            if($member.Tipo -eq 'foreignSecurityPrincipal'){
                $Context.MembershipIncomplete=$true
                $Context.Issues.Add([pscustomobject]@{Etapa='EXPANSAO';Alvo=$member.DN;Codigo='REFERENCIA_EXTERNA_NAO_RESOLVIDA'})
            }
            if ($member.Tipo -eq 'group') {
                if ($Context.Catalog.ContainsKey($member.DN)) {
                    $queue.Enqueue([pscustomobject]@{Grupo=$Context.Catalog[$member.DN];Caminho=($node.Caminho+' > '+$member.Nome)})
                } else { $Context.MembershipIncomplete=$true;$Context.Issues.Add([pscustomobject]@{Etapa='EXPANSAO';Alvo=$member.DN;Codigo='GRUPO_EXTERNO_OU_NAO_VISIVEL_NAO_EXPANDIDO'}) }
            }
        }
        if($Context.PartialGroups.ContainsKey($key) -and $Context.PartialGroups[$key]){$Context.MembershipIncomplete=$true}
    }
    # Caminho informativo: cada grupo e expandido uma vez, nao enumera todas as rotas possiveis.
    return @($rows)
}
function Get-ParentGroupSids($Context,[string]$Sid) {
    $found=@{};$todo=[Collections.Generic.Queue[string]]::new();$todo.Enqueue($Sid)
    while ($todo.Count) {
        $s=$todo.Dequeue()
        if ($found.ContainsKey($s)) {continue};$found[$s]=$true
        foreach ($g in $Context.Catalog.Values) {
            if (-not $Context.Names.ContainsKey($s)) {continue}
            $childDN=$Context.Names[$s].DistinguishedName
            if ($childDN -in @($g.member)) { $todo.Enqueue($g.SID.Value) }
        }
    }
    return $found
}
function Resolve-PilotPrincipal($Context,[string]$Sid) {
    if($Context.Names.ContainsKey($Sid)){return $Context.Names[$Sid].Name}
    $key='PRINCIPAL:'+ $Sid
    if(-not $Context.Cache.ContainsKey($key)){
        $known=@{'S-1-5-9'='Enterprise Domain Controllers';'S-1-5-11'='Authenticated Users';'S-1-5-18'='SYSTEM'}
        if($known.ContainsKey($Sid)){$Context.Cache[$key]=$known[$Sid]}
        else{
            try{$Context.Cache[$key]=([Security.Principal.SecurityIdentifier]::new($Sid)).Translate([Security.Principal.NTAccount]).Value}
            catch{$Context.Cache[$key]=$Sid}
        }
    }
    return $Context.Cache[$key]
}
function Add-PilotAcl($Context,$Object,[string]$Kind) {
    try {
        if ($null -eq $Object.nTSecurityDescriptor) {throw 'ACL_AUSENTE'}
        foreach ($ace in $Object.nTSecurityDescriptor.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
            $sid=$ace.IdentityReference.Value
            $name=Resolve-PilotPrincipal $Context $sid
            $scopeNames=if([string]$ace.ActiveDirectoryRights -match 'ExtendedRight'){$Context.RightNames}else{$Context.SchemaNames}
            $fallbackNames=if([string]$ace.ActiveDirectoryRights -match 'ExtendedRight'){$Context.SchemaNames}else{$Context.RightNames}
            $row=[pscustomobject]@{Alvo=$Object.DistinguishedName;Classe=$Kind;Principal=$name;SIDPrincipal=$sid;
                Tipo=[string]$ace.AccessControlType;Direitos=[string]$ace.ActiveDirectoryRights;
                Herdada=[bool]$ace.IsInherited;Heranca=[string]$ace.InheritanceType;
                TipoObjeto=$ace.ObjectType.ToString();TipoObjetoHerdado=$ace.InheritedObjectType.ToString();
                PermissaoEspecifica=(Get-AclScopeName $scopeNames $ace.ObjectType.ToString() 'Direito/propriedade' $fallbackNames);
                Aplicacao=(Get-AclScopeName $Context.SchemaNames $ace.InheritedObjectType.ToString() 'Classe descendente')}
            $Context.AclRows.Add($row)
            if(-not $Context.AclBySid.ContainsKey($sid)){$Context.AclBySid[$sid]=[Collections.Generic.List[object]]::new()}
            $Context.AclBySid[$sid].Add($row)
        }
    } catch { $Context.Issues.Add([pscustomobject]@{Etapa='LEITURA_ACL';Alvo=$Object.DistinguishedName;Codigo=(Get-SafeError $_)}) }
}
function Invoke-Pilot {
    param($ServidorAD,$PastaSaida,$TodosPadroes,$LimiteOUs,$LimiteGPOs,[bool]$ColetaDominio=$false,[bool]$Planejar=$false,[bool]$ColetaRegionais=$false,[bool]$ExportarUsuarios=$false)
    if($ColetaDominio -or $ColetaRegionais){Invoke-RegionalCollection $ServidorAD $PastaSaida $Planejar $ColetaDominio $ExportarUsuarios;return}
    if($Planejar){throw 'PLANEJAMENTO_REQUER_COLETA_REGIONAIS'}
    $context=New-PilotContext
    $state=$null
    $run=[guid]::NewGuid().ToString('N')
    if (-not $PastaSaida) { $PastaSaida=Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Piloto-AD-V2' }
    $folder=Join-Path ([IO.Path]::GetFullPath($PastaSaida)) ((Get-Date -Format 'yyyyMMdd-HHmmss')+'-'+$run.Substring(0,8))
    New-Item -ItemType Directory -Path $folder -Force | Out-Null
    $shots=Join-Path $folder 'evidencias';New-Item -ItemType Directory -Path $shots -Force | Out-Null
    $records=[Collections.Generic.List[object]]::new()
    $metadata=[ordered]@{Versao='piloto-1.39';Id=$run;Classificacao='RESTRITA';Inicio=(Get-Date).ToString('o');Coletor=$env:COMPUTERNAME;Identidade=[Security.Principal.WindowsIdentity]::GetCurrent().Name;
        Dominio='NAO_CONSULTADO';ServidorConsultado='NAO_CONSULTADO';IPServidorConsultado='Não resolvido';InicioConsultas='NAO_INICIADAS';Escopo='PILOTO: raiz do dominio, amostra de OUs/GPOs e objetos dos grupos selecionados; nao e revisao completa';LimiteOUs=$LimiteOUs;LimiteGPOs=$LimiteGPOs}
    $metadata.Modo='AMOSTRA'
    function Add-Control([string]$Code,[string]$Title,[string]$GroupName,[string]$Operation,[object[]]$Data,[bool]$Incomplete) {
        $images=@();$captureError=$null
        $presentation=(Get-Date).ToString('o')
        try {
            $header=@(Get-CompactEvidenceHeader $metadata.Dominio $GroupName $metadata.Coletor $metadata.ServidorConsultado $Code $Incomplete $metadata.IPServidorConsultado)
            $images=@(Write-Evidence $state $shots $Code $header $Data $context.DomainDN)
        } catch { $images=@(Get-PartialEvidenceImages $_); $captureError=Get-SafeError $_; $context.Issues.Add([pscustomobject]@{Etapa='CAPTURA';Alvo=$Code;Codigo=$captureError}) }
        $records.Add([pscustomobject]@{Id=$Code;Titulo=$Title;Grupo=$GroupName;Operacao=$Operation;ApresentacaoSolicitadaEm=$presentation;Registros=$Data;Quantidade=$Data.Count;ConsultaParcial=$Incomplete;Capturas=$images;FalhaCaptura=$captureError})
    }
    try {
        try { $state=Initialize-EvidenceDesktop }
        catch { $context.Issues.Add([pscustomobject]@{Etapa='PREPARACAO_VISUAL';Alvo=$metadata.Coletor;Codigo=(Get-SafeError $_)}) }
        $metadata.InicioConsultas=(Get-Date).ToString('o')
        Import-Module ActiveDirectory -ErrorAction Stop
        $initial=@{ErrorAction='Stop'};if($ServidorAD){$initial.Server=$ServidorAD}
        $domain=Get-ADDomain @initial
        if(-not $ServidorAD){$ServidorAD=$domain.PDCEmulator}
        $context.DomainDN=$domain.DistinguishedName;$context.DomainSID=$domain.DomainSID.Value;$context.Server=$ServidorAD
        $metadata.Dominio=$domain.DNSRoot;$metadata.ServidorConsultado=$ServidorAD;$metadata.IPServidorConsultado=Resolve-EvidenceDCAddress $ServidorAD
        $q=@{Server=$ServidorAD;ErrorAction='Stop'}
        Write-Host 'Consultando catalogos do dominio e nomes das permissoes...' -ForegroundColor Cyan
        $root=Get-ADRootDSE @q
        Initialize-AclNames $context $root
        $specs=@(
            @{Code='DomainAdmins';SID=($context.DomainSID+'-512')},@{Code='Administrators';SID='S-1-5-32-544'}
        )
        if($TodosPadroes){
            $specs+=@(@{Code='AccountOperators';SID='S-1-5-32-548'},@{Code='ServerOperators';SID='S-1-5-32-549'},@{Code='BackupOperators';SID='S-1-5-32-551'},@{Code='PrintOperators';SID='S-1-5-32-550'})
            if($root.rootDomainNamingContext -eq $context.DomainDN){$specs+=@(@{Code='SchemaAdmins';SID=($context.DomainSID+'-518')},@{Code='EnterpriseAdmins';SID=($context.DomainSID+'-519')})}
            else{$metadata.NaoAplicaveis='SchemaAdmins/EnterpriseAdmins existem na raiz da floresta; nao consultados neste dominio filho.'}
        }
        $selected=[Collections.Generic.List[object]]::new()
        # Catalogo unico para grupos pais e expansao. Nenhuma busca individual por usuario.
        foreach($g in @(Get-ADGroup -SearchBase $context.DomainDN -Filter * -Properties member @q)){
            $context.Catalog[$g.DistinguishedName]=$g;$context.Names[$g.SID.Value]=$g
        }
        $metadata.GruposVisiveisCatalogo=$context.Catalog.Count
        foreach($spec in $specs){
            try{
                $g=Get-ADGroup -Identity $spec.SID -Properties nTSecurityDescriptor @q
                $selected.Add([pscustomobject]@{Code=$spec.Code;Grupo=$g})
            }catch{$context.Issues.Add([pscustomobject]@{Etapa='LOCALIZAR_GRUPO';Alvo=$spec.Code;Codigo=(Get-SafeError $_)})}
        }
        $targets=[Collections.Generic.List[object]]::new()
        try{$o=Get-ADObject -Identity $context.DomainDN -Properties nTSecurityDescriptor @q;$targets.Add([pscustomobject]@{Objeto=$o;Classe='DOMINIO'})}
        catch{$context.Issues.Add([pscustomobject]@{Etapa='CONSULTAR_RAIZ';Alvo=$context.DomainDN;Codigo=(Get-SafeError $_)})}
        if($LimiteOUs -gt 0){
            try{foreach($o in @(Get-ADOrganizationalUnit -SearchBase $context.DomainDN -Filter * @q | Sort-Object DistinguishedName | Select-Object -First $LimiteOUs)){
                $withAcl=Get-ADOrganizationalUnit -Identity $o.DistinguishedName -Properties nTSecurityDescriptor @q
                $targets.Add([pscustomobject]@{Objeto=$withAcl;Classe='OU'})
            }}catch{$context.Issues.Add([pscustomobject]@{Etapa='CONSULTAR_OUS';Alvo='AMOSTRA';Codigo=(Get-SafeError $_)})}
        }
        if($LimiteGPOs -gt 0){
            try{foreach($o in @(Get-ADObject -SearchBase $context.DomainDN -LDAPFilter '(objectClass=groupPolicyContainer)' @q | Sort-Object DistinguishedName | Select-Object -First $LimiteGPOs)){
                $withAcl=Get-ADObject -Identity $o.DistinguishedName -Properties nTSecurityDescriptor @q
                $targets.Add([pscustomobject]@{Objeto=$withAcl;Classe='GPO'})
            }}catch{$context.Issues.Add([pscustomobject]@{Etapa='CONSULTAR_GPOS';Alvo='AMOSTRA';Codigo=(Get-SafeError $_)})}
        }
        foreach($s in $selected){$targets.Add([pscustomobject]@{Objeto=$s.Grupo;Classe='GRUPO'})}
        foreach($target in $targets){Add-PilotAcl $context $target.Objeto $target.Classe}
        Write-Host ('ACLs processadas: {0} alvos. Preparando evidencias por grupo...' -f $targets.Count) -ForegroundColor Cyan
        $metadata.AlvosConsultados=@($targets|ForEach-Object{$_.Objeto.DistinguishedName}|Sort-Object -Unique)
        $metadata.QuantidadeAlvos=$metadata.AlvosConsultados.Count
        $metadata.GruposSelecionados=@($selected|ForEach-Object{[pscustomobject]@{Codigo=$_.Code;Nome=$_.Grupo.Name;SID=$_.Grupo.SID.Value;DN=$_.Grupo.DistinguishedName}})
        $aclIncomplete=@($context.Issues|Where-Object Etapa -match 'ACL|CONSULTAR').Count -gt 0
        foreach($selection in $selected){
            $g=$selection.Grupo;$code=$selection.Code
            $sids=Get-ParentGroupSids $context $g.SID.Value
            $permissions=@(foreach($sid in $sids.Keys){if($context.AclBySid.ContainsKey($sid)){$context.AclBySid[$sid].ToArray()}})|Sort-Object Alvo,SIDPrincipal,Tipo,Direitos,TipoObjeto,TipoObjetoHerdado
            Add-Control ($code+'-permissoes') 'Permissoes recebidas nos alvos auditados (diretas ou via grupos pais)' $g.Name 'DACLs: raiz/OUs/GPOs/grupos; principal = grupo ou ancestral de associacao' @($permissions) $aclIncomplete
            $members=@(Get-ExpandedMembers $context $g)
            Add-Control ($code+'-membros') 'Membros diretos, grupo primario e expansao de grupos' $g.Name 'Get-ADGroupMember por grupo + busca primaryGroupID; cache por grupo' $members $context.MembershipIncomplete
        }
    }catch{$context.Issues.Add([pscustomobject]@{Etapa='COLETA';Alvo=$metadata.Dominio;Codigo=(Get-SafeError $_)})}
    finally{
        try{
            if($context.Issues.Count){
                Add-Control 'falhas' 'Falhas e limitacoes desta execucao' 'NAO_APLICAVEL' 'Registro do coletor; sem mensagem bruta ou credenciais' @($context.Issues.ToArray()) $true
            }
        }catch{}
        $metadata.Fim=(Get-Date).ToString('o')
        $metadata.Resultado=if($context.Issues.Count){'PILOTO_COM_FALHAS_OU_LIMITACOES'}else{'PILOTO_CONCLUIDO_NO_ESCOPO_AMOSTRAL'}
        $metadata.TotalFalhas=$context.Issues.Count
        $metadata.TotalImagens=@($records|ForEach-Object{$_.Capturas}).Count
        [ordered]@{Execucao=$metadata;Controles=@($records.ToArray());Falhas=@($context.Issues.ToArray())}|ConvertTo-Json -Depth 14|Set-Content -LiteralPath (Join-Path $folder 'Coleta-Piloto.json') -Encoding UTF8
        try{if(-not (Close-EvidenceDesktop $state)){throw 'ENCERRAMENTO_INCOMPLETO'}}catch{
            $metadata.AvisosFinalizacao=@('JANELAS_NAO_CONFIRMADAS')
            Write-Warning 'Coleta preservada; fechamento das janelas nao confirmado.'
            Write-ReviewMetric 'finalization_warning'
            [ordered]@{Execucao=$metadata;Controles=@($records.ToArray());Falhas=@($context.Issues.ToArray())}|ConvertTo-Json -Depth 14|Set-Content -LiteralPath (Join-Path $folder 'Coleta-Piloto.json') -Encoding UTF8
        }
        @('Classificacao: RESTRITA',('Resultado: '+$metadata.Resultado),('Controles: '+$records.Count),('Imagens: '+$metadata.TotalImagens),('Falhas/limitacoes: '+$metadata.TotalFalhas),('Pasta: '+$folder))|Set-Content -LiteralPath (Join-Path $folder 'Resumo.txt') -Encoding UTF8
        Write-Host ('Concluido. Resultados: '+$folder)
    }
}
if($MyInvocation.InvocationName -ne '.'){
    try{
        $folder=Invoke-Pilot -ServidorAD $ServidorAD -PastaSaida $PastaSaida -TodosPadroes:$TodosPadroes -LimiteOUs $LimiteOUs -LimiteGPOs $LimiteGPOs -ColetaDominio:$ColetaDominio -Planejar:$Planejar -ColetaRegionais:$ColetaRegionais -ExportarUsuarios:$ColetaDominio
        if($ColetaDominio){Invoke-ReviewGeneration (Join-Path $folder 'Coleta-Piloto.json') -SomenteUsuarios}
    }
    catch{Write-Error 'Nao foi possivel finalizar o piloto. Verifique a pasta de resultados, RSAT, politica de scripts e sessao grafica. Nenhuma mensagem bruta foi exportada.'}
}
