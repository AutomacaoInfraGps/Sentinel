$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Coletar-PilotoAD.ps1')
function Assert($Condition,[string]$Message){if(-not $Condition){throw $Message}}
$script:dn='DC=TESTE,DC=invalid';$script:sid='S-1-5-21-111111111-222222222-333333333'
$script:regionals=@(('OU=Regional A,OU=Estado,OU=Regionais,'+$script:dn),('OU=Regional B,OU=Estado,OU=Regionais,'+$script:dn))
$script:ous=@(foreach($r in $script:regionals){
    [pscustomobject]@{Name=($r.Split(',')[0].Substring(3));DistinguishedName=$r}
    foreach($n in @('Grupos','Departamentos','Computadores','Computador_Monitoramento')){[pscustomobject]@{Name=$n;DistinguishedName=('OU='+$n+','+$r)}}
})
$script:groups=@(foreach($s in @(@('GGS_Suporte_COMPARTILHADO','1100'),@('GGS_Bloqueio_OU_A','1101'),@('GGS_Bloqueio_OU_B','1102'),@('ProjetoNaoRegional','1103'),@('GGS_Suporte_Corporativo','1104'),@('Grupo Auxiliar','1105'))){
    $parent=if($s[1] -eq '1100' -or $s[1] -eq '1101'){'OU=Grupos,'+$script:regionals[0]}elseif($s[1] -eq '1102'){'OU=Grupos,'+$script:regionals[1]}else{'CN=Users,'+$script:dn}
    [pscustomobject]@{Name=$s[0];DistinguishedName=('CN='+$s[0]+','+$parent);SID=[pscustomobject]@{Value=($script:sid+'-'+$s[1])};member=@()}
})
$script:standards=@(foreach($standardSid in @(($script:sid+'-512'),'S-1-5-32-544','S-1-5-32-548','S-1-5-32-549','S-1-5-32-551','S-1-5-32-550',($script:sid+'-518'),($script:sid+'-519'))){
    [pscustomobject]@{Name=('Padrao-'+$standardSid);DistinguishedName=('CN=Padrao-'+$standardSid+',CN=Users,'+$script:dn);SID=[pscustomobject]@{Value=$standardSid};member=@()}
})
$script:users=@(foreach($s in @(@('AtivoA',$true),@('Desativado',$false),@('AtivoC',$true))){[pscustomobject]@{Name=$s[0];SamAccountName=$s[0];ObjectClass='user';DistinguishedName=('CN='+$s[0]+',CN=Users,'+$script:dn);Enabled=[bool]$s[1]}})
function New-TestAcl([string]$BlockSID){
    $rules=@(foreach($s in @(@(($script:sid+'-1100'),'Allow',$false),@($BlockSID,'Deny',$false),@(($script:sid+'-1103'),'Allow',$false),@(($script:sid+'-1104'),'Allow',$true))){
        [pscustomobject]@{IdentityReference=[pscustomobject]@{Value=$s[0]};AccessControlType=$s[1];IsInherited=$s[2];ActiveDirectoryRights=[DirectoryServices.ActiveDirectoryRights]::GenericAll;InheritanceType=[DirectoryServices.ActiveDirectorySecurityInheritance]::All;ObjectType=[guid]::Empty;InheritedObjectType=[guid]::Empty}
    })
    $acl=[pscustomobject]@{Rules=$rules};$acl|Add-Member ScriptMethod GetAccessRules {param($explicit,$inherited,$type) return $this.Rules};return $acl
}
$script:aclReads=[Collections.Generic.List[string]]::new();$script:memberCalls=@{};$script:userCalls=0;$script:guiCalls=0;$script:rootReads=0
function Import-Module{[CmdletBinding()]param($Name)}
function Get-ADDomain{[CmdletBinding()]param($Server) [pscustomobject]@{DNSRoot='TESTE.invalid';DistinguishedName=$script:dn;DomainSID=[pscustomobject]@{Value=$script:sid};PDCEmulator='DC.TESTE.invalid'}}
function Get-ADRootDSE{[CmdletBinding()]param($Server) [pscustomobject]@{rootDomainNamingContext=$script:dn;configurationNamingContext=('CN=Configuration,'+$script:dn);schemaNamingContext=('CN=Schema,CN=Configuration,'+$script:dn)}}
function Get-ADGroup{[CmdletBinding()]param($SearchBase,$Filter,$Properties,$Server,$Identity)
    if($Identity){
        $g=($script:standards|Where-Object{$_.SID.Value -eq $Identity}).PSObject.Copy()
        $g|Add-Member nTSecurityDescriptor (New-TestAcl ($script:sid+'-1101'))
        return $g
    }
    Assert (-not ($Properties -contains 'nTSecurityDescriptor')) 'Nao pode ler ACLs de todos os grupos'
    return @($script:groups)+@($script:standards)
}
function Get-ADUser{[CmdletBinding()]param($SearchBase,$Filter,$Properties,$Server,$Identity)
    Assert (-not $Identity) 'Nao pode consultar usuario por usuario'
    $script:userCalls++;return $script:users
}
function Get-ADObject{[CmdletBinding()]param($SearchBase,$SearchScope,$LDAPFilter,$Properties,$Server,$Identity)
    if($Identity -eq $script:dn){$script:rootReads++;return [pscustomobject]@{DistinguishedName=$Identity;nTSecurityDescriptor=(New-TestAcl ($script:sid+'-1101'))}}
    if($LDAPFilter -like '*primaryGroupID*'){return}
    if($LDAPFilter -eq '(objectClass=controlAccessRight)' -or $LDAPFilter -eq '(schemaIDGUID=*)'){return}
    throw 'CONSULTA_FORA_ESCOPO_REGIONAL'
}
function Get-ADOrganizationalUnit{[CmdletBinding()]param($SearchBase,$SearchScope,$Filter,$Properties,$Server,$Identity)
    if(-not $Identity){Assert (-not ($Properties -contains 'nTSecurityDescriptor')) 'ACLs de todas as subpastas nao devem ser lidas';return $script:ous}
    Assert ($script:regionals -contains $Identity) 'ACL fora da OU regional'
    $script:aclReads.Add($Identity)
    $rid=if($Identity -eq $script:regionals[0]){'1101'}else{'1102'}
    [pscustomobject]@{DistinguishedName=$Identity;nTSecurityDescriptor=(New-TestAcl ($script:sid+'-'+$rid))}
}
function Get-ADGroupMember{[CmdletBinding()]param($Identity,$Server)
    if(-not $script:memberCalls.ContainsKey($Identity)){$script:memberCalls[$Identity]=0};$script:memberCalls[$Identity]++
    $g=$script:groups|Where-Object DistinguishedName -eq $Identity
    if(-not $g -and @($script:standards|Where-Object DistinguishedName -eq $Identity).Count){return}
    switch($g.Name){
        'GGS_Suporte_COMPARTILHADO' {
            $script:users[0];$script:users[1]
            $aux=$script:groups|Where-Object Name -eq 'Grupo Auxiliar'
            [pscustomobject]@{Name=$aux.Name;SamAccountName=$aux.Name;ObjectClass='group';DistinguishedName=$aux.DistinguishedName}
        }
        'Grupo Auxiliar' {$script:users[0];$script:users[2]}
        {$_ -like 'GGS_Bloqueio_OU_*'} {
            $support=$script:groups|Where-Object Name -eq 'GGS_Suporte_COMPARTILHADO'
            [pscustomobject]@{Name=$support.Name;SamAccountName=$support.Name;ObjectClass='group';DistinguishedName=$support.DistinguishedName}
            $script:users[1]
        }
        default{throw 'GRUPO_FORA_ESCOPO_NAO_DEVE_SER_EXPANDIDO'}
    }
}
function Initialize-EvidenceDesktop{$script:guiCalls++;throw 'CONSOLE_CLASSICO_NAO_VISIVEL_USE_INICIAR_PILOTO_CMD'}
function Close-EvidenceDesktop($State){return $true}
# Delegacao no estado e bloqueio None no estado: nao inventar ACE na OU filha.
$ancestorContext=New-PilotContext;$ancestorContext.DomainDN=$script:dn
foreach($g in $script:groups){$ancestorContext.Names[$g.SID.Value]=$g}
$naming=New-PilotContext
$naming.Names['novo']=[pscustomobject]@{Name='GGS_Bloqueio_OU_Regional'}
$naming.Names['antigo']=[pscustomobject]@{Name='GGS_Bloqueio_Regional'}
Assert (Test-KnownDelegation $naming ([pscustomobject]@{SIDPrincipal='novo';Herdada=$false;Tipo='Deny';Direitos='GenericAll'})) 'Padrao GGS_Bloqueio_OU_ nao reconhecido'
Assert (-not (Test-KnownDelegation $naming ([pscustomobject]@{SIDPrincipal='antigo';Herdada=$false;Tipo='Deny';Direitos='GenericAll'}))) 'Prefixo antigo ainda classificado como bloqueio de OU'
$stateDN='OU=Estado,OU=Regionais,'+$script:dn
$rootDN='OU=Regionais,'+$script:dn
$threeRegions=@($script:regionals|ForEach-Object{[pscustomobject]@{DN=$_}})+@([pscustomobject]@{DN=('OU=Regional C,OU=OutroEstado,'+$rootDN)})
Assert ((Get-RegionalCommonRoot $threeRegions $script:dn) -eq $rootDN) 'Limite da busca superior incorreto'
$inheritedRules=@([pscustomobject]@{SIDPrincipal=($script:sid+'-1100');Herdada=$true},[pscustomobject]@{SIDPrincipal=($script:sid+'-1104');Herdada=$true})
$stateCache=@{}
$stateCache[$stateDN]=@([pscustomobject]@{SIDPrincipal=($script:sid+'-1100');Herdada=$false;Tipo='Allow';Heranca='Descendents'},[pscustomobject]@{SIDPrincipal=($script:sid+'-1101');Herdada=$false;Tipo='Deny';Heranca='None'})
$sources=@{}
$foundSupport=@(Find-RegionalAncestorGroups $ancestorContext $script:regionals[0] 'suporte' $inheritedRules $rootDN $stateCache $sources)
$foundBlock=@(Find-RegionalAncestorGroups $ancestorContext $script:regionals[0] 'bloqueio' $inheritedRules $rootDN $stateCache $sources)
Assert ($foundSupport.Count -eq 1 -and $foundSupport[0].Name -eq 'GGS_Suporte_COMPARTILHADO') 'Suporte herdado da OU superior nao resolvido'
Assert ($foundBlock.Count -eq 1 -and $sources[$foundBlock[0].SID.Value].Regras[0].Heranca -eq 'None') 'Bloqueio superior None foi perdido ou convertido em regra filha'
Assert (@(Find-RegionalAncestorGroups $ancestorContext $script:regionals[1] 'suporte' @($inheritedRules[1]) $rootDN $stateCache @{}).Count -eq 0) 'Corporativo global voltou ao escopo regional'
Assert ($script:aclReads.Count -eq 0) 'Cache de ancestrais foi ignorado'
$temp=Join-Path ([IO.Path]::GetTempPath()) ('PILOTO-AD-TESTE-'+[guid]::NewGuid().ToString('N'))
try{
    Invoke-Pilot -ServidorAD '' -PastaSaida $temp -TodosPadroes:$false -LimiteOUs 1 -LimiteGPOs 1 -ColetaRegionais:$true -Planejar:$true|Out-Null
    $file=Get-ChildItem -LiteralPath $temp -Filter Coleta-Piloto.json -Recurse|Select-Object -First 1
    $j=Get-Content -LiteralPath $file.FullName -Raw -Encoding UTF8|ConvertFrom-Json
    Assert ($j.Execucao.QuantidadeRegionais -eq 2) 'Regionais aninhadas nao descobertas'
    Assert ($j.Execucao.TotalFalhas -eq 0) ('Planejamento com falha: '+($j.Falhas|ConvertTo-Json -Compress))
    Assert ($j.Controles.Count -eq 10) 'Esperados exatamente cinco tipos por regional'
    Assert ($j.Execucao.AlvosACLConsultados.Count -eq 2 -and $script:aclReads.Count -eq 2) 'ACLs fora das regionais'
    Assert ($j.Execucao.Resultado -eq 'PLANEJAMENTO_SEM_CAPTURAS' -and $script:guiCalls -eq 0) 'Planejar abriu GUI ou alegou captura'
    Assert ($j.Execucao.TotalImagens -eq 0 -and @(Get-ChildItem $temp -Filter '*.png' -Recurse).Count -eq 0) 'Planejamento fabricou prints'
    Assert ($script:userCalls -eq 1) 'Estado dos usuarios deve ser consultado em lote'
    Assert (@($script:memberCalls.Values|Where-Object{$_ -gt 1}).Count -eq 0) 'Grupo consultado repetidamente'
    Assert (@($j.Controles|Where-Object Grupo -match 'Corporativo|ProjetoNaoRegional').Count -eq 0) 'Permissoes globais causaram expansao do escopo'
    Assert (@($j.Controles|Where-Object TipoEvidencia -eq 'suporte-delegacoes'|ForEach-Object{$_.Registros}|Where-Object{$_.Principal -ne 'GGS_Suporte_COMPARTILHADO' -or $script:regionals -notcontains $_.Alvo}).Count -eq 0) 'Delegacoes incluem outros grupos ou subpastas'
    foreach($c in @($j.Controles|Where-Object TipoEvidencia -eq 'suporte-membros')){
        Assert ($c.Quantidade -eq 2) 'Ativos desativados/duplicados perdidos'
        Assert (@($c.Registros|Where-Object Login -eq 'Desativado').Count -eq 0) 'Usuario desativado exibido como ativo'
        $active=@($c.Registros|Where-Object Login -eq 'AtivoA')[0]
        Assert ($active.Caminho -match 'Grupo Auxiliar') 'Associacao alternativa perdida na deduplicacao'
    }
    foreach($c in @($j.Controles|Where-Object TipoEvidencia -eq 'bloqueio-membros')){
        Assert ($c.Quantidade -eq 1 -and $c.Registros[0].Tipo -eq 'group') 'Bloqueio expandiu grupos ou incluiu usuario desativado'
    }
    Assert (@($j.Controles|Where-Object ReutilizadaDe).Count -eq 1) 'Lista de suporte compartilhada nao foi reaproveitada'
    Assert ($j.Execucao.EstimativaCapturas -gt 0 -and $j.Execucao.EstimativaCapturas -lt 40) 'Estimativa descontrolada na amostra pequena'
    # Segunda rodada com captura indisponivel: falha explicita, sem sucesso falso.
    $second=Join-Path $temp 'captura';Invoke-RegionalCollection '' $second $false|Out-Null
    $f=Get-ChildItem -LiteralPath $second -Filter Coleta-Piloto.json -Recurse|Select-Object -First 1
    $failed=Get-Content $f.FullName -Raw -Encoding UTF8|ConvertFrom-Json
    Assert ($failed.Execucao.Resultado -eq 'COLETA_REGIONAL_COM_FALHAS_OU_LIMITACOES' -and $failed.Execucao.TotalImagens -eq 0) 'Falha visual virou sucesso'
    Assert ($script:guiCalls -eq 1) 'Preparacao visual indevida'
    # O comando de dominio preserva o bloco padrao, sem espalhar suas ACLs por todas as OUs.
    $combined=Join-Path $temp 'dominio'
    Invoke-Pilot -ServidorAD '' -PastaSaida $combined -TodosPadroes:$false -LimiteOUs 1 -LimiteGPOs 1 -ColetaDominio:$true -Planejar:$true|Out-Null
    $f=Get-ChildItem -LiteralPath $combined -Filter Coleta-Piloto.json -Recurse|Select-Object -First 1
    $full=Get-Content $f.FullName -Raw -Encoding UTF8|ConvertFrom-Json
    Assert ($full.Execucao.TotalFalhas -eq 0) ('Bloco padrao falhou: '+($full.Falhas|ConvertTo-Json -Compress))
    Assert ($full.Execucao.Modo -eq 'AD_FOCADO' -and $full.Controles.Count -eq 27) 'Bloco padrao ou visao geral perdido ou escopo expandido'
    $rootOverview=@($full.Controles|Where-Object TipoEvidencia -eq 'acl-geral-permissoes')
    Assert ($rootOverview.Count -eq 1 -and $rootOverview[0].GrupoDN -eq $script:dn) 'Dominio sem OU comum perdeu visao geral da raiz'
    Assert ($full.Execucao.AlvosGlobaisACLConsultados.Count -eq 9 -and $script:rootReads -eq 1) 'Raiz deve ser lida uma vez; sem varredura global de ACLs'
    function Get-ADComputer{[CmdletBinding()]param($SearchBase,$Filter,$Properties,$Server) return @()}
    # O processo real e testado em Testar-ExportacaoParalela.ps1; aqui mantemos os mocks de AD.
    function Start-ReviewUsersExport($Context,$Folder){
        $snapshot=New-PilotContext
        foreach($key in @('DomainDN','DomainSID','Server')){$snapshot[$key]=$Context[$key]}
        $snapshot.Catalog=$Context.Catalog.Clone()
        [pscustomobject]@{Context=$snapshot}
    }
    function Complete-ReviewUsersExport($Task){Get-DetailedReviewUsers $Task.Context}
    $reviewRoot=Join-Path $temp 'revisao'
    $reviewFolder=Invoke-Pilot -ServidorAD '' -PastaSaida $reviewRoot -TodosPadroes:$false -LimiteOUs 1 -LimiteGPOs 1 -ColetaDominio:$true -Planejar:$true -ExportarUsuarios:$true
    Assert ($reviewFolder -is [string] -and (Test-Path -LiteralPath $reviewFolder)) 'Pasta da revisao nao retornada'
    $review=Get-Content -LiteralPath (Join-Path $reviewFolder 'Coleta-Piloto.json') -Raw -Encoding UTF8|ConvertFrom-Json
    Assert ($review.ExportacaoUsuarios.Registros.Count -eq 3 -and @($review.ExportacaoUsuarios.Registros|Where-Object Ativo -eq $false).Count -eq 1) 'Revisao completa perdeu usuarios ativos ou desativados'
    Assert ($review.Execucao.ExportacaoUsuariosEmParalelo -eq $true) 'Modo ambos nao iniciou exportacao em paralelo'
    Assert ($review.Execucao.ResponsavelElaboracao -eq [Security.Principal.WindowsIdentity]::GetCurrent().Name) 'Autoria real nao preservada'
    Assert ($review.Execucao.ElaboracaoEm -eq $review.Execucao.Inicio) 'Data de elaboracao nao corresponde a coleta'
    Assert ($review.Documento.ColetaLocalServidores -eq 'PLANEJADO') 'Planejamento confundido com consulta local concluida'
    & {
        function Initialize-EvidenceDesktop{throw 'MODO_SEM_INTERFACE_ABRIU_DESKTOP'}
        function Close-EvidenceDesktop{throw 'MODO_SEM_INTERFACE_TENTOU_FECHAR_DESKTOP'}
        function Write-Evidence{throw 'MODO_SEM_INTERFACE_TENTOU_CAPTURAR'}
        function Start-ReviewUsersExport{throw 'MODO_SEM_INTERFACE_ABRIU_PROCESSO_VISUAL'}
        $callsBefore=$script:userCalls
        $headlessFolder=Invoke-RegionalCollection -PastaSaida (Join-Path $temp 'sem-interface') -IncludeStandards $true -ExportReview $true -SemInterface $true
        $headless=Get-Content -LiteralPath (Join-Path $headlessFolder 'Coleta-Piloto.json') -Raw -Encoding UTF8|ConvertFrom-Json
        Assert ($headless.Execucao.Modalidade -eq 'CONSULTA_ESTRUTURADA_SEM_INTERFACE' -and -not $headless.Execucao.SomentePlanejamento) 'Consulta estruturada confundida com planejamento'
        Assert ($headless.Execucao.TotalFalhas -eq 0 -and $headless.Execucao.Resultado -eq 'CONSULTA_ESTRUTURADA_CONCLUIDA_NO_ESCOPO') 'Modo sem interface nao concluiu'
        Assert ($headless.Execucao.TotalImagens -eq 0 -and $headless.Controles.Count -gt 0) 'Consulta estruturada perdeu registros ou fabricou imagem'
        Assert ($script:userCalls -eq $callsBefore+1 -and $headless.ExportacaoUsuarios.Registros.Count -eq 3) 'Sem interface deveria reutilizar uma consulta completa de usuarios'
        Assert ($headless.Execucao.Coletor -and $headless.Execucao.IPColetor -and $headless.Execucao.ServidorConsultado -and $headless.Execucao.IPServidorConsultado) 'Faltou rastreabilidade do coletor ou DC'
        Assert ($headless.Execucao.InicioConsultas -and $headless.Execucao.FimConsultas -and $headless.Execucao.FusoHorario) 'Faltaram horarios da consulta'
        $cliRoot=Join-Path $temp 'sem-interface-cli'
        . (Join-Path $PSScriptRoot 'Coletar-AD-SemInterface.ps1') -PastaSaida $cliRoot -ServidorAD 'DC.TESTE.invalid' -SomenteColeta
        $cli=@(Get-ChildItem -LiteralPath $cliRoot -Filter Coleta-Piloto.json -Recurse)
        Assert ($cli.Count -eq 1) 'CLI ignorou a pasta solicitada'
        $cliReport=Get-Content -LiteralPath $cli[0].FullName -Raw -Encoding UTF8|ConvertFrom-Json
        Assert ($cliReport.Execucao.ServidorConsultado -eq 'DC.TESTE.invalid') 'CLI ignorou o DC solicitado'
        Assert (Test-Path -LiteralPath (Join-Path $cli[0].DirectoryName 'Registro-Consulta.jsonl')) 'CLI somente coleta nao preservou log'
    }
    & {
        $warnings=@(Invoke-RegionalCollection '' (Join-Path $temp 'sem-desktop-paralelo') $false $false $true 'Manual' 'ambos' 3>&1)
        $noDesktop=$warnings[-1]
        $saved=Get-Content -LiteralPath (Join-Path $noDesktop 'Coleta-Piloto.json') -Raw -Encoding UTF8|ConvertFrom-Json
        Assert ($saved.Execucao.TotalImagens -eq 0 -and $saved.Execucao.TotalFalhas -gt 0) 'Desktop indisponivel virou coleta de sucesso'
        Assert (($warnings -join '|') -match 'NENHUMA captura foi concluida') 'Zero imagens foi informado como evidencias coletadas'
        Assert (@($saved.Controles|Where-Object{(-not $_.FalhaCaptura) -and (-not $_.Capturas.Count)}).Count -eq 0) 'Controle sem captura e sem justificativa'
    }
    & {
        $oldProgress=$env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE
        try{
            $env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE=Join-Path $temp 'progresso-paralelo.json'
            function Initialize-EvidenceDesktop{return @{Synthetic=$true}}
            function Write-Evidence($State,$Folder,$Prefix,$Header,$Records,$DomainDN){
                Assert (-not (Test-Path -LiteralPath ($env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE+'.desktop-released'))) 'Capturou depois de liberar o desktop'
                $path=Join-Path $Folder ($Prefix+'.png')
                Set-Content -LiteralPath $path -Value 'Metadados sinteticos; NAO e screenshot' -Encoding UTF8
                [pscustomobject]@{Arquivo=($Prefix+'.png');SHA256=(Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash}
            }
            function Complete-ReviewUsersExport($Task){
                Assert (Test-Path -LiteralPath ($env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE+'.desktop-released')) 'XLSX aguardado antes de liberar as outras capturas'
                $checkpoint=@(Get-ChildItem -LiteralPath (Join-Path $temp 'liberacao-desktop') -Filter Coleta-Piloto.json -Recurse)
                Assert ($checkpoint.Count -eq 1) 'Evidencias nao foram preservadas antes da liberacao'
                $saved=Get-Content -LiteralPath $checkpoint[0].FullName -Raw -Encoding UTF8|ConvertFrom-Json
                Assert ($saved.Controles.Count -gt 0) 'Checkpoint perdeu os controles'
                Assert ($saved.Execucao.TotalImagens -gt 0 -and $saved.Execucao.TotalFalhas -eq 0) 'Liberou desktop sem concluir as capturas sinteticas'
                return Get-DetailedReviewUsers $Task.Context
            }
            $null=Invoke-RegionalCollection '' (Join-Path $temp 'liberacao-desktop') $false $false $true 'Manual' 'ambos'
        }finally{$env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE=$oldProgress}
    }
    & {
        $script:closingRoot=Join-Path $temp 'falha-fechamento'
        function Close-EvidenceDesktop($State){
            Assert (@(Get-ChildItem -LiteralPath $script:closingRoot -Filter Coleta-Piloto.json -Recurse).Count -eq 1) 'Coleta nao foi salva antes de fechar janelas'
            return $false
        }
        $completedFolder=Invoke-RegionalCollection '' $script:closingRoot $true $true $true 'Manual' 'ambos'
        $completed=Get-Content -LiteralPath (Join-Path $completedFolder 'Coleta-Piloto.json') -Raw -Encoding UTF8|ConvertFrom-Json
        Assert ($completed.Execucao.TotalFalhas -eq 0) 'Fechamento de janelas invalidou a coleta'
        Assert ($completed.Execucao.AvisosFinalizacao -contains 'JANELAS_NAO_CONFIRMADAS') 'Aviso de fechamento nao foi preservado'
    }
    & {
        function Complete-ReviewUsersExport($Task){throw 'FALHA_SINTETICA_EXPORTACAO'}
        $partialFolder=Invoke-RegionalCollection '' (Join-Path $temp 'falha-exportacao') $true $true $true 'Manual' 'ambos'
        $partial=Get-Content -LiteralPath (Join-Path $partialFolder 'Coleta-Piloto.json') -Raw -Encoding UTF8|ConvertFrom-Json
        Assert (@($partial.Falhas|Where-Object Etapa -eq 'EXPORTACAO_USUARIOS').Count -eq 1) 'Falha paralela nao foi registrada'
        Assert ($partial.Controles.Count -gt 1) 'Falha do XLSX descartou controles das evidencias'
        Assert (-not $partial.ExportacaoUsuarios) 'Falha do XLSX produziu dados de sucesso'
    }
    $aclBefore=$script:aclReads.Count;$guiBefore=$script:guiCalls
    $xlsxFolder=Invoke-RegionalCollection '' (Join-Path $temp 'somente-xlsx') $true $true $true 'Manual' 'xlsx'
    $xlsx=Get-Content -LiteralPath (Join-Path $xlsxFolder 'Coleta-Piloto.json') -Raw -Encoding UTF8|ConvertFrom-Json
    Assert ($xlsx.ExportacaoUsuarios.Registros.Count -eq 3 -and $xlsx.Controles.Count -eq 0) 'Extracao XLSX consultou ou gerou evidencias'
    Assert (-not $xlsx.PSObject.Properties['InventarioServidores']) 'Extracao XLSX gerou inventario do documento'
    Assert ($script:aclReads.Count -eq $aclBefore -and $script:guiCalls -eq $guiBefore) 'Extracao XLSX leu ACLs ou abriu GUI'
    & {
        function Get-DiscoveredRegionals {param($OrganizationalUnits) return @()}
        $without=Invoke-RegionalCollection '' (Join-Path $temp 'sem-regionais') $true $true $true 'Manual'
        $data=Get-Content -LiteralPath (Join-Path $without 'Coleta-Piloto.json') -Raw -Encoding UTF8|ConvertFrom-Json
        Assert (@($data.Controles|Where-Object TipoEvidencia -like 'padrao-*').Count -eq 16) 'Ausencia de regionais impediu bloco padrao'
        Assert ($data.Execucao.TotalFalhas -eq 0) 'Ausencia opcional de regionais virou falha'
        Assert (@($data.Execucao.OmissoesOpcionais|Where-Object Motivo -eq 'SEM_ESTRUTURA_REGIONAL_COMPATIVEL').Count -eq 1) 'Omissao nao registrada nos metadados'
    }
    $originalGroup=${function:Get-ADGroup}
    $originalOU=${function:Get-ADOrganizationalUnit}
    foreach($caseFamily in @('nenhuma','suporte','bloqueio')){
        & {
            function Get-ADGroup{[CmdletBinding()]param($SearchBase,$Filter,$Properties,$Server,$Identity)
                if($Identity){return & $originalGroup @PSBoundParameters}
                $pattern=if($caseFamily -eq 'suporte'){'GGS_Suporte_*'}elseif($caseFamily -eq 'bloqueio'){'GGS_Bloqueio_OU_*'}else{'NAO_EXISTE'}
                return @($script:groups|Where-Object Name -like $pattern)+@($script:standards)
            }
            function Get-ADGroupMember{[CmdletBinding()]param($Identity,$Server) return @()}
            if($caseFamily -eq 'nenhuma'){
                function Get-ADOrganizationalUnit{[CmdletBinding()]param($SearchBase,$SearchScope,$Filter,$Properties,$Server,$Identity) throw 'NAO_DEVE_CONSULTAR_OUS_SEM_GRUPOS_OPCIONAIS'}
            }
            $folder=Invoke-RegionalCollection '' (Join-Path $temp ('opcional-'+$caseFamily)) $true $true $true 'Manual'
            $data=Get-Content -LiteralPath (Join-Path $folder 'Coleta-Piloto.json') -Raw -Encoding UTF8|ConvertFrom-Json
            Assert ($data.Execucao.TotalFalhas -eq 0) ('Familia opcional gerou falha: '+$caseFamily)
            Assert (@($data.Controles|Where-Object TipoEvidencia -like 'padrao-*').Count -eq 16) 'Padroes perdidos ao omitir grupos opcionais'
            Assert ($data.ExportacaoUsuarios.Registros.Count -eq 3) 'Usuarios ativos ou desativados perdidos ao omitir grupos opcionais'
            Assert (@($data.Controles|Where-Object Grupo -eq 'NAO_IDENTIFICADO').Count -eq 0) 'Controles ficticios foram gerados'
            $expected=if($caseFamily -eq 'suporte'){6}elseif($caseFamily -eq 'bloqueio'){4}else{0}
            Assert (@($data.Controles|Where-Object{$_.TipoEvidencia -notlike 'padrao-*' -and $_.TipoEvidencia -ne 'acl-geral-permissoes'}).Count -eq $expected) 'Familia existente perdeu evidencias ou familia ausente foi capturada'
            if($caseFamily -eq 'nenhuma'){
                $guiBefore=$script:guiCalls
                $emptyFolder=Invoke-RegionalCollection '' (Join-Path $temp 'somente-opcionais-ausentes') $false $false $true 'Manual'
                $empty=Get-Content -LiteralPath (Join-Path $emptyFolder 'Coleta-Piloto.json') -Raw -Encoding UTF8|ConvertFrom-Json
                Assert ($empty.Controles.Count -eq 0 -and $empty.Execucao.TotalFalhas -eq 0) 'Escopo opcional vazio gerou controles ou falhas'
                Assert ($script:guiCalls -eq $guiBefore) 'Escopo vazio abriu janelas sem necessidade'
            }
        }
    }
    & {
        function Get-ADOrganizationalUnit{[CmdletBinding()]param($SearchBase,$SearchScope,$Filter,$Properties,$Server,$Identity)
            $obj=& $originalOU @PSBoundParameters
            if($Identity -eq $script:regionals[1]){
                $obj.nTSecurityDescriptor.Rules=@($obj.nTSecurityDescriptor.Rules|Where-Object{$_.IdentityReference.Value -ne ($script:sid+'-1100')})
            }
            return $obj
        }
        $folder=Invoke-RegionalCollection '' (Join-Path $temp 'sem-vinculo-regional') $true $true $true 'Manual'
        $data=Get-Content -LiteralPath (Join-Path $folder 'Coleta-Piloto.json') -Raw -Encoding UTF8|ConvertFrom-Json
        Assert ($data.Execucao.TotalFalhas -eq 0 -and $data.Controles.Count -eq 24) 'Ausencia de suporte em uma regional nao foi omitida isoladamente'
        Assert (@($data.Execucao.OmissoesOpcionais|Where-Object Motivo -eq 'SEM_GRUPO_VINCULADO_NESTA_REGIONAL').Count -eq 1) 'Omissao regional nao registrada'
    }
    & {
        function Get-ADOrganizationalUnit{[CmdletBinding()]param($SearchBase,$SearchScope,$Filter,$Properties,$Server,$Identity)
            if($Identity){throw 'FALHA_LEITURA_SIMULADA'}
            return & $originalOU @PSBoundParameters
        }
        $folder=Invoke-RegionalCollection '' (Join-Path $temp 'falha-acl-real') $true $true $true 'Manual'
        $data=Get-Content -LiteralPath (Join-Path $folder 'Coleta-Piloto.json') -Raw -Encoding UTF8|ConvertFrom-Json
        Assert (@($data.Falhas|Where-Object Etapa -eq 'ACL_REGIONAL').Count -eq 2) 'Omissao opcional escondeu erros de leitura'
        Assert (@($data.Controles|Where-Object TipoEvidencia -eq 'falhas').Count -eq 1) 'Falha real perdeu evidencia de justificativa'
    }
    & {
        $savedGroups=$script:groups;$savedOUs=$script:ous
        $originalMembers=${function:Get-ADGroupMember}
        try{
            $commonDN='OU=Estado,OU=Regionais,'+$script:dn
            $extraDN='OU=Unidade sem estrutura,'+$commonDN
            $matrixDN='OU=Unidade administrativa,'+$commonDN
            $readOnlyDN='OU=Somente leitura,'+$commonDN
            $departmentDN='OU=Departamento interno,'+$extraDN
            $script:ous+=@([pscustomobject]@{Name='Estado';DistinguishedName=$commonDN})
            foreach($dnExtra in @($extraDN,$matrixDN,$readOnlyDN,$departmentDN)){
                $script:ous+=@([pscustomobject]@{Name=$dnExtra.Split(',')[0].Substring(3);DistinguishedName=$dnExtra})
            }
            $computerGroup=[pscustomobject]@{Name='GGS_Computadores_Dominio';DistinguishedName=('CN=GGS_Computadores_Dominio,CN=Users,'+$script:dn);SID=[pscustomobject]@{Value=($script:sid+'-1150')};member=@()}
            $script:groups+=@($computerGroup)
            function Get-ADOrganizationalUnit{[CmdletBinding()]param($SearchBase,$SearchScope,$Filter,$Properties,$Server,$Identity)
                if(-not $Identity){return $script:ous}
                if($script:regionals -contains $Identity){return & $originalOU @PSBoundParameters}
                Assert ($Identity -ne $departmentDN) 'Subpasta de departamento foi consultada'
                Assert ($Identity -in @($commonDN,$extraDN,$matrixDN,$readOnlyDN)) 'Consulta fora dos alvos de descoberta'
                $script:aclReads.Add($Identity)
                $acl=New-TestAcl ($script:sid+'-1101')
                if($Identity -eq $commonDN){
                    $corporate=$acl.Rules[0].PSObject.Copy();$corporate.IdentityReference=[pscustomobject]@{Value=($script:sid+'-1104')}
                    $computer=$acl.Rules[0].PSObject.Copy();$computer.IdentityReference=[pscustomobject]@{Value=($script:sid+'-1150')}
                    $acl.Rules=@($corporate,$computer)
                }elseif($Identity -eq $matrixDN){
                    $acl.Rules[0].IdentityReference=[pscustomobject]@{Value=($script:sid+'-1104')}
                    $acl.Rules[1].IdentityReference=[pscustomobject]@{Value=($script:sid+'-1102')}
                }elseif($Identity -eq $readOnlyDN){
                    $ace=$acl.Rules[0];$ace.ActiveDirectoryRights=[DirectoryServices.ActiveDirectoryRights]::ReadProperty
                    $acl.Rules=@($ace)
                }
                [pscustomobject]@{DistinguishedName=$Identity;nTSecurityDescriptor=$acl}
            }
            function Get-ADGroupMember{[CmdletBinding()]param($Identity,$Server)
                if($Identity -eq $computerGroup.DistinguishedName){
                    foreach($g in @($script:groups|Where-Object Name -in @('GGS_Suporte_COMPARTILHADO','GGS_Suporte_Corporativo'))){
                        [pscustomobject]@{Name=$g.Name;SamAccountName=$g.Name;ObjectClass='group';DistinguishedName=$g.DistinguishedName}
                    }
                }elseif($Identity -like 'CN=GGS_Suporte_Corporativo,*'){$script:users[0]}
                else{return & $originalMembers @PSBoundParameters}
            }
            $beforeReads=$script:aclReads.Count
            $folder=Invoke-RegionalCollection '' (Join-Path $temp 'delegacoes-complementares') $true $true $true 'Manual'
            $data=Get-Content -LiteralPath (Join-Path $folder 'Coleta-Piloto.json') -Raw -Encoding UTF8|ConvertFrom-Json
            Assert ($data.Execucao.TotalFalhas -eq 0) ('Descoberta complementar falhou: '+($data.Falhas|ConvertTo-Json -Compress))
            Assert ($data.Execucao.OUsComplementares.Count -eq 2) 'OU sem estrutura nao encontrada ou OU de leitura entrou no escopo'
            Assert (@($data.Controles|Where-Object{$_.Regional -eq $extraDN -and $_.TipoEvidencia -ne 'complementar-padrao-permissoes'}).Count -eq 5) 'OU complementar perdeu vinculo, membros ou permissoes'
            Assert (@($data.Controles|Where-Object{$_.Regional -eq $matrixDN -and $_.TipoEvidencia -eq 'complementar-padrao-permissoes'}).Count -eq 1) 'Permissoes de Domain Admins na OU complementar nao foram coletadas'
            $corporateMembers=@($data.Controles|Where-Object{$_.Grupo -eq 'GGS_Suporte_Corporativo' -and $_.TipoEvidencia -eq 'delegado-membros'})
            Assert ($corporateMembers.Count -eq 1) 'Grupo corporativo nao coletado na OU comum'
            Assert (@($data.Controles|Where-Object{$_.Regional -eq $matrixDN -and $_.TipoEvidencia -eq 'suporte-membros' -and $_.ReutilizadaDe -eq $corporateMembers[0].Id}).Count -eq 1) 'Lista corporativa nao reaproveitada na OU administrativa'
            $computerControls=@($data.Controles|Where-Object Grupo -eq 'GGS_Computadores_Dominio')
            Assert ($computerControls.Count -eq 4) 'Grupo de computadores perdeu localizacao, membros diretos, usuarios ativos ou permissoes'
            $direct=@($computerControls|Where-Object TipoEvidencia -eq 'delegado-membros-diretos')[0]
            Assert ($direct.Quantidade -eq 2 -and @($direct.Registros|Where-Object ModoMembros -ne 'DIRETOS_GRUPO').Count -eq 0) 'Lista direta de computadores foi expandida ou rotulada como bloqueio'
            $active=@($computerControls|Where-Object TipoEvidencia -eq 'delegado-membros')[0]
            Assert ($active.Quantidade -eq 2 -and @($active.Registros|Where-Object Login -eq 'Desativado').Count -eq 0) 'Usuarios ativos de apoio perdidos, repetidos ou desativados incluidos'
            $reads=@($script:aclReads|Select-Object -Skip $beforeReads)
            Assert (@($reads|Group-Object|Where-Object Count -gt 1).Count -eq 0) 'Uma ACL foi consultada repetidamente'
            Assert ($data.Execucao.EstimativaCapturas -lt 70) 'Capturas complementares multiplicaram o escopo'
            Assert (@($data.Controles|Where-Object Grupo -eq 'ProjetoNaoRegional').Count -eq 0) 'Grupo generico de projeto entrou no escopo'
            $overview=@($data.Controles|Where-Object TipoEvidencia -eq 'acl-geral-permissoes')
            Assert ($overview.Count -eq 1 -and $overview[0].GrupoDN -eq $commonDN) 'OU comum com nome generico nao recebeu visao geral unica'
            Assert ($overview[0].Quantidade -eq 2 -and @($overview[0].Registros|Where-Object SIDPrincipal -eq ($script:sid+'-1150')).Count -eq 1) 'Visao geral filtrou entradas da ACL'
            $headerOverview=@(Get-RegionalHeader $data.Execucao $overview[0]) -join '|'
            Assert ($headerOverview.Contains('Alvo: '+$commonDN) -and $headerOverview -notmatch 'SIDGrupo:|Grupo:') 'OU foi rotulada como grupo na evidencia'
            $newGetter=${function:Get-ADOrganizationalUnit}
            & {
                function Get-ADOrganizationalUnit{[CmdletBinding()]param($SearchBase,$SearchScope,$Filter,$Properties,$Server,$Identity)
                    if($Identity -eq $commonDN){throw [UnauthorizedAccessException]::new('FALHA_SIMULADA')}
                    return & $newGetter @PSBoundParameters
                }
                $failedFolder=Invoke-RegionalCollection '' (Join-Path $temp 'falha-ou-comum') $true $true $true 'Manual'
                $failed=Get-Content -LiteralPath (Join-Path $failedFolder 'Coleta-Piloto.json') -Raw -Encoding UTF8|ConvertFrom-Json
                Assert (@($failed.Falhas|Where-Object{$_.Alvo -eq $commonDN -and $_.Codigo -eq 'ACESSO_NEGADO'}).Count -eq 1) 'Falha da OU comum foi omitida ou consultada repetidamente'
                Assert (@($failed.Controles|Where-Object{$_.Grupo -eq 'GGS_Computadores_Dominio' -and $_.TipoEvidencia -eq 'delegado-permissoes' -and $_.ConsultaParcial}).Count -eq 1) 'ACL geral indisponivel virou permissao completa'
                Assert (@($failed.Controles|Where-Object{$_.TipoEvidencia -eq 'acl-geral-permissoes' -and $_.ConsultaParcial}).Count -eq 1) 'Falha da visao geral virou evidencia completa'
            }
        }finally{$script:groups=$savedGroups;$script:ous=$savedOUs}
    }
    Write-Output 'Testes OK: grupos opcionais, OUs sem estrutura, delegacoes corporativas, membros diretos e usuarios de apoio, cache e reaproveitamento, falhas reais. Sem AD/rede/prints reais.'
}finally{
    $resolved=[IO.Path]::GetFullPath($temp)
    $prefix=[IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')+'\PILOTO-AD-TESTE-'
    if($resolved.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase) -and (Test-Path -LiteralPath $resolved)){Remove-Item -LiteralPath $resolved -Recurse -Force}
}
