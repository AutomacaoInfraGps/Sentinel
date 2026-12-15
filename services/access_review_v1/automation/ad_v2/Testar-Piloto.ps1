$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Coletar-PilotoAD.ps1')
function Assert($Condition,[string]$Message){if(-not $Condition){throw $Message}}
$principalContext=New-PilotContext
foreach($pair in @(@('S-1-5-9','Enterprise Domain Controllers'),@('S-1-5-11','Authenticated Users'),@('S-1-5-18','SYSTEM'))){
    Assert ((Resolve-PilotPrincipal $principalContext $pair[0]) -eq $pair[1]) 'Identidade padrao do Windows sem nome'
}
Assert ((Resolve-PilotPrincipal $principalContext 'SID_INVALIDO_TESTE') -eq 'SID_INVALIDO_TESTE') 'Identidade desconhecida perdeu referencia original'
$principalContext.Names['S-1-5-9']=[pscustomobject]@{Name='Nome do catalogo'}
Assert ((Resolve-PilotPrincipal $principalContext 'S-1-5-9') -eq 'Nome do catalogo') 'Nome do catalogo foi sobrescrito'
$windowLayout=Get-EvidenceWindowLayout @{Left=0;Top=0;Width=1686;Height=848}
Assert ($windowLayout.Left -eq 843 -and $windowLayout.Width -eq 843 -and $windowLayout.Height -eq 848) 'Layout nao corresponde ao encaixe Win+Direita'
$windowLayout=Get-EvidenceWindowLayout @{Left=-1920;Top=40;Width=1920;Height=1040}
Assert ($windowLayout.Left -eq -960 -and $windowLayout.Top -eq 40 -and $windowLayout.Width -eq 960) 'Layout perdeu origem do monitor ou area da barra de tarefas'
try{Get-EvidenceWindowLayout @{Left=0;Top=0;Width=1024;Height=768};throw 'ERRO_ESPERADO_AUSENTE'}catch{Assert ($_.Exception.Message -eq 'RESOLUCAO_INSUFICIENTE_SISTEMA_E_CONSOLE') 'Resolucao insuficiente nao detectada'}
$wrapped=@(Split-EvidenceText 'ABCDEFGHIJ' 3)
Assert (($wrapped -join '') -eq 'ABCDEFGHIJ') 'Quebra de linhas perdeu conteudo'
Assert (@($wrapped|Where-Object Length -gt 3).Count -eq 0) 'Linha maior que largura'
Assert ((@(Split-EvidenceText "A`e[31mB" 40) -join '') -notmatch [char]27) 'Controle de terminal nao removido'
$lines=@(1..23|ForEach-Object{'Linha '+$_})
$pages=@(Get-EvidencePages $lines 7)
Assert ($pages.Count -eq 4) 'Quantidade de paginas'
Assert ((@($pages|ForEach-Object{$_.Linhas}) -join '|') -eq ($lines -join '|')) 'Cobertura de todas as linhas'
Assert (@(Get-EvidencePages @() 7).Count -eq 1) 'Consulta vazia precisa evidencia'
try{Get-EvidencePages $lines 0;throw 'ERRO_ESPERADO_AUSENTE'}catch{Assert ($_.Exception.Message -eq 'AREA_CONSOLE_INSUFICIENTE') 'Area pequena nao detectada'}
$domainDN='DC=Exemplo,DC=invalid'
Assert ((ConvertTo-RelativeADPath 'CN=Pessoa,OU=Usuarios Administrativos,OU=Exemplo,DC=Exemplo,DC=invalid' $domainDN) -eq 'CN=Pessoa,OU=Usuarios Administrativos') 'DN repetiu raiz organizacional'
Assert ((ConvertTo-RelativeADPath 'CN=Pessoa,CN=Users,DC=Exemplo,DC=invalid' $domainDN) -eq 'CN=Pessoa,CN=Users') 'DN padrao perdeu contexto'
Assert ((ConvertTo-RelativeADPath 'CN=Pessoa,OU=Outro,DC=Externo,DC=local' $domainDN) -eq 'CN=Pessoa,OU=Outro,DC=Externo,DC=local') 'Dominio externo nao pode ser ocultado'
Assert ((ConvertTo-RelativeADPath $domainDN $domainDN) -eq 'Raiz do domínio') 'Raiz ficou sem nome'
$header=@(Get-CompactEvidenceHeader 'exemplo.invalid' 'Administrators' 'COLETOR' 'DC' 'Administrators-membros' $false)
Assert ($header.Count -eq 4) 'Cabecalho nao compacto'
Assert ($header[3] -eq 'Coletor: COLETOR | DC: DC | IP: Não resolvido') 'IP ausente sem justificativa'
$headerIP=@(Get-CompactEvidenceHeader 'exemplo.invalid' 'Grupo' 'COLETOR' 'dc.exemplo.invalid' 'Grupo-membros' $false '192.0.2.10')
Assert ($headerIP[3] -eq 'Coletor: COLETOR | DC: dc.exemplo.invalid | IP: 192.0.2.10') 'IP do DC ausente no cabecalho'
Assert ((Resolve-EvidenceDCAddress '192.0.2.10') -eq '192.0.2.10') 'Endereco IPv4 alterado'
Assert ((Resolve-EvidenceDCAddress '::1') -eq '::1') 'Endereco IPv6 alterado'
Assert ((Resolve-EvidenceDCAddress '') -eq 'Não resolvido') 'Servidor ausente inventou IP'
$ipStyle=@(Get-EvidenceStyledLines $headerIP[3] 120)
Assert (($ipStyle[0].Partes|Where-Object Cor -eq 'Green'|ForEach-Object{$_.Texto}) -join '' -eq 'Coletor:DC:IP:') 'IP fora do padrao verde'
Assert (($header -join '|') -notmatch 'Controle:|Inicio das consultas:|Apresentacao em:|Operacao:|Escopo:|Consulta:') 'Metadados marcados ainda na tela'
Assert ((@(Get-CompactEvidenceHeader 'exemplo.invalid' 'Grupo' 'COLETOR' 'DC' 'Grupo-membros' $true) -join '') -match 'ATENÇÃO') 'Nao esconder consulta parcial'
$sample=[pscustomobject]@{Nome='Nome completo';Login='login';Tipo='user';Origem='MEMBRO_DIRETO';GrupoOrigem='Administrators';Caminho='Administrators';DN='CN=Pessoa,CN=Users,DC=Exemplo,DC=invalid'}
$blocks=@(Get-EvidenceBlocks @($sample,$sample,$sample) 100 $domainDN)
foreach($case in @('Classificação: RESTRITA','Classificacao: RESTRITA','Domínio: exemplo.invalid','Evidência: Permissões','Herança: None','#0001 Alvo: OU=Exemplo','Classe: OU | Principal: Grupo Exemplo','Direitos: WriteProperty, GenericAll','ATENÇÃO: consulta parcial','ATENCAO: consulta parcial','')){
    foreach($width in @(7,55,100)){
        $styled=@(Get-EvidenceStyledLines $case $width)
        $plain=@(Split-EvidenceText $case $width)
        Assert (($styled.Texto -join '|') -ceq ($plain -join '|')) 'Cor alterou texto ou quebra de linhas'
        foreach($line in $styled){Assert ((@($line.Partes|ForEach-Object{$_.Texto}) -join '') -ceq $line.Texto) 'Segmentos perderam caracteres'}
    }
}
$restriction=@(Get-EvidenceStyledLines 'Classificação: RESTRITA' 100)
Assert (@($restriction[0].Partes|Where-Object Cor -ne 'Red').Count -eq 0) 'Classificacao nao vermelha'
$title=@(Get-EvidenceStyledLines '#0001 Alvo: Raiz do dominio' 100)
Assert (($title[0].Partes|Where-Object Cor -eq 'Green'|ForEach-Object{$_.Texto}) -join '' -eq '#0001 Alvo:') 'Titulo nao verde'
Assert (($title[0].Partes|Where-Object Cor -eq 'White'|ForEach-Object{$_.Texto}) -join '' -eq ' Raiz do dominio') 'Descricao do titulo nao branca'
$fields=@(Get-EvidenceStyledLines 'Classe: OU | Principal: Grupo Exemplo' 100)
Assert (($fields[0].Partes|Where-Object Cor -eq 'Cyan'|ForEach-Object{$_.Texto}) -join '' -eq 'Classe:Principal:') 'Rotulos nao destacados'
Assert (($fields[0].Partes|Where-Object Cor -eq 'White'|ForEach-Object{$_.Texto}) -join '' -eq ' OU |  Grupo Exemplo') 'Valores nao brancos'
$longValue=@(Get-EvidenceStyledLines ('Direitos: '+('A'*120)) 55)
Assert (@($longValue[1].Partes|Where-Object Cor -ne 'White').Count -eq 0) 'Continuacao do valor herdou cor de rotulo'
foreach($block in $blocks){Assert (($block.Estilos.Texto -join '|') -ceq ($block.Linhas -join '|')) 'Estilos fora da paginacao'}
& {
    $script:colorWrites=[Collections.Generic.List[object]]::new()
    function Write-Host {param($Object,$ForegroundColor,[switch]$NoNewline) $script:colorWrites.Add([pscustomobject]@{Texto=$Object;Cor=$ForegroundColor;SemQuebra=[bool]$NoNewline})}
    Write-EvidenceStyledLine $fields[0]
    Assert (($script:colorWrites.Texto -join '') -ceq $fields[0].Texto) 'Renderizacao perdeu texto'
    Assert (@($script:colorWrites|Where-Object {-not $_.SemQuebra}).Count -eq 1) 'Renderizacao mudou numero de linhas'
}
Assert (($blocks[0].Linhas -join '') -notmatch 'DC=Exemplo') 'DN longo no bloco'
foreach($field in @('Nome:','Login:','Tipo:','Origem:','GrupoOrigem:','Caminho:','DN:')){Assert (($blocks[0].Linhas -join '') -match [regex]::Escape($field)) 'Campo de membro desapareceu'}
$blockPages=@(Get-EvidenceBlockPages $blocks 9)
Assert ($blockPages.Count -eq 2) 'Paginas por blocos'
Assert ($blockPages[0].Linhas.Count -eq 8) 'Registro foi partido mesmo cabendo em uma pagina'
Assert ((@($blockPages|ForEach-Object{$_.Linhas}) -join '|') -eq (@($blocks|ForEach-Object{$_.Linhas}) -join '|')) 'Paginacao por registros perdeu linhas'
$oversized=@([pscustomobject]@{Registro=1;Linhas=$lines})
$largePages=@(Get-EvidenceBlockPages $oversized 7)
Assert ($largePages.Count -eq 4 -and $largePages[1].ContinuacaoRegistro -eq 1) 'Registro extenso sem continuacao explicita'

# Cmdlets simulados: nenhuma importacao AD, credencial ou chamada a rede.
function Import-Module{[CmdletBinding()]param($Name)}
$script:dn='DC=TESTE,DC=invalid';$script:sid='S-1-5-21-111111111-222222222-333333333'
$script:memberCalls=@{};$script:primaryCalls=0
$sd=New-Object System.DirectoryServices.ActiveDirectorySecurity
$sd.SetOwner([Security.Principal.SecurityIdentifier]::new($script:sid+'-500'))
$sd.AddAccessRule((New-Object System.DirectoryServices.ActiveDirectoryAccessRule([Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'),[DirectoryServices.ActiveDirectoryRights]::GenericAll,[Security.AccessControl.AccessControlType]::Allow)))
$script:admin=[pscustomobject]@{Name='Domain Admins';DistinguishedName=('CN=Admins,'+$script:dn);SID=[pscustomobject]@{Value=($script:sid+'-512')};member=@('CN=Suporte,'+$script:dn);nTSecurityDescriptor=$sd}
$script:builtin=[pscustomobject]@{Name='Administrators';DistinguishedName=('CN=BuiltinAdmins,'+$script:dn);SID=[pscustomobject]@{Value='S-1-5-32-544'};member=@($script:admin.DistinguishedName);nTSecurityDescriptor=$sd}
$script:support=[pscustomobject]@{Name='Suporte';DistinguishedName=('CN=Suporte,'+$script:dn);SID=[pscustomobject]@{Value=($script:sid+'-1100')};member=@($script:admin.DistinguishedName);nTSecurityDescriptor=$sd}
function Get-ADDomain{[CmdletBinding()]param($Server) [pscustomobject]@{DistinguishedName=$script:dn;PDCEmulator='DC.TESTE.invalid';DomainSID=[pscustomobject]@{Value=$script:sid};DNSRoot='TESTE.invalid'}}
function Get-ADRootDSE{[CmdletBinding()]param($Server) [pscustomobject]@{rootDomainNamingContext=$script:dn}}
function Get-ADGroup{[CmdletBinding()]param($SearchBase,$Filter,$Properties,$Server,$Identity)
    $all=@($script:admin,$script:builtin,$script:support)
    if($Identity){return $all|Where-Object{$_.SID.Value -eq $Identity -or $_.DistinguishedName -eq $Identity}}
    return $all
}
function Get-ADGroupMember{[CmdletBinding()]param($Identity,$Server)
    if(-not $script:memberCalls.ContainsKey($Identity)){$script:memberCalls[$Identity]=0};$script:memberCalls[$Identity]++
    $g=@($script:admin,$script:builtin,$script:support)|Where-Object DistinguishedName -eq $Identity|Select-Object -First 1
    foreach($m in $g.member){
        $child=@($script:admin,$script:builtin,$script:support)|Where-Object DistinguishedName -eq $m|Select-Object -First 1
        [pscustomobject]@{Name=$child.Name;SamAccountName=$child.Name;ObjectClass='group';DistinguishedName=$child.DistinguishedName}
    }
}
function Get-ADObject{[CmdletBinding()]param($LDAPFilter,$SearchBase,$Server,$Properties,$Identity)
    if($LDAPFilter -like '*primaryGroupID*'){
        $script:primaryCalls++
        if($LDAPFilter -like '*primaryGroupID=512*'){[pscustomobject]@{Name='Usuario Primario';sAMAccountName='teste.primario';ObjectClass='user';DistinguishedName=('CN=Primario,'+$script:dn)}}
        return
    }
    if($Identity){[pscustomobject]@{DistinguishedName=$Identity;nTSecurityDescriptor=$script:admin.nTSecurityDescriptor}}
}
function Initialize-EvidenceDesktop{throw 'CONSOLE_CLASSICO_NAO_VISIVEL_USE_INICIAR_PILOTO_CMD'}
function Close-EvidenceDesktop($State){return $true}

$ctx=New-PilotContext;$ctx.DomainSID=$script:sid;$ctx.DomainDN=$script:dn;$ctx.Server='DC.TESTE.invalid'
foreach($g in @($script:admin,$script:builtin,$script:support)){$ctx.Catalog[$g.DistinguishedName]=$g;$ctx.Names[$g.SID.Value]=$g}
$expanded=@(Get-ExpandedMembers $ctx $script:admin)
Assert (@($expanded|Where-Object Origem -eq 'GRUPO_PRIMARIO').Count -eq 1) 'Associacao primaria perdida'
$again=@(Get-ExpandedMembers $ctx $script:builtin)
Assert (@($script:memberCalls.Values|Where-Object{$_ -gt 1}).Count -eq 0) 'Grupo consultado varias vezes'
Assert ($script:primaryCalls -eq 2) 'Consulta por pessoa ou primary de Builtin indevido'
Assert ((Get-ParentGroupSids $ctx $script:admin.SID.Value).ContainsKey('S-1-5-32-544')) 'Grupo pai ausente'
Assert ($ctx.MembershipIncomplete -eq $false) 'Ciclo local nao e falha de consulta'

$temp=Join-Path ([IO.Path]::GetTempPath()) ('PILOTO-AD-TESTE-'+[guid]::NewGuid().ToString('N'))
try{
    Invoke-Pilot -ServidorAD '' -PastaSaida $temp -TodosPadroes:$false -LimiteOUs 0 -LimiteGPOs 0|Out-Null
    $file=Get-ChildItem -LiteralPath $temp -Filter Coleta-Piloto.json -Recurse|Select-Object -First 1
    $result=Get-Content -LiteralPath $file.FullName -Raw -Encoding UTF8|ConvertFrom-Json
    Assert ($result.Controles.Count -eq 5) 'Faltaram controles ou registro de falhas'
    Assert ($result.Execucao.TotalImagens -eq 0) 'Teste nao pode fabricar screenshot'
    Assert (@($result.Falhas|Where-Object Etapa -eq 'PREPARACAO_VISUAL').Count -eq 1) 'Falha visual omitida'
    Assert (@($result.Controles|Where-Object Id -eq 'DomainAdmins-permissoes'|ForEach-Object{$_.Registros}).Count -gt 0) 'Permissao via grupo pai perdida'
    & {
        # Testa apenas metadados, usando TXT temporario; nenhuma imagem e criada.
        function Start-Sleep {param($Milliseconds)}
        & {
            $script:needsRepair=$false;$script:pagePaints=0;$script:pageRepairs=0;$script:pageCaptures=0
            function Test-EvidenceConsoleLayout($State){return -not $script:needsRepair}
            function Set-EvidenceWindowLayout($State){$script:pageRepairs++;$script:needsRepair=$false}
            function Write-EvidencePageContent{$script:pagePaints++}
            function Save-EvidenceScreen($State,$Path){
                $script:pageCaptures++
                if($script:pageCaptures -eq 1){$script:needsRepair=$true;throw 'CONSOLE_NAO_POSICIONADO_NO_MONITOR'}
                Set-Content -LiteralPath $Path -Value 'METADADOS DE TESTE; NAO E UMA IMAGEM' -Encoding UTF8
            }
            $state=@{Teste=$true}
            $records=@([pscustomobject]@{Campo='teste'})
            $images=@(Write-Evidence $state $temp 'pagina-sintetica' @('Cabecalho de teste') $records)
            Assert ($images.Count -eq 1 -and $images[0].Tentativas -eq 2) 'Deslocamento nao repetiu captura com contagem correta'
            Assert ($script:pagePaints -eq 2 -and $script:pageRepairs -eq 1) 'Pagina nao foi redesenhada apos reposicionar console'
            $script:pageCaptures=0
            function Save-EvidenceScreen($State,$Path){$script:pageCaptures++;$script:needsRepair=$true;throw 'CONSOLE_NAO_POSICIONADO_NO_MONITOR'}
            try{Write-Evidence $state $temp 'pagina-falha' @('Cabecalho de teste') $records;throw 'CORTE_PERMANENTE_ACEITO'}catch{
                Assert ($_.Exception.Message -eq 'CONSOLE_NAO_POSICIONADO_NO_MONITOR' -and $script:pageCaptures -eq 3) 'Corte permanente nao respeitou limite'
            }
            Assert (-not (Test-Path -LiteralPath (Join-Path $temp 'pagina-falha-001.png'))) 'Corte permanente criou imagem valida'
        }
        $script:focusAttempts=0
        function Save-EvidenceScreen {param($State,$Path) $script:focusAttempts++;if($script:focusAttempts -lt 3){throw 'OUTRA_JANELA_EM_PRIMEIRO_PLANO'}}
        Assert ((Save-EvidenceWithRetry @{} 'NAO_USADO') -eq 3 -and $script:focusAttempts -eq 3) 'Retry de foco nao limitado a tres'
        $script:focusAttempts=0
        function Save-EvidenceScreen {param($State,$Path) $script:focusAttempts++;throw 'JANELA_MUDOU_DE_MONITOR'}
        try{Save-EvidenceWithRetry @{} 'NAO_USADO';throw 'ERRO_ESPERADO_AUSENTE'}catch{Assert ($_.Exception.Message -eq 'JANELA_MUDOU_DE_MONITOR' -and $script:focusAttempts -eq 1) 'Mudanca de monitor nao deve ser ocultada por retry'}
        function Save-EvidenceScreen {param($State,$Path) Set-Content -LiteralPath $Path -Value 'Metadados de teste, nao e screenshot' -Encoding UTF8}
        $captures=[Collections.Generic.List[object]]::new()
        $page=[pscustomobject]@{Inicio=1;Fim=1;Registros=1}
        $previousHome=$env:SENTINEL_ACCESS_REVIEW_HOME
        $previousProgress=$env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE
        try{
            $env:SENTINEL_ACCESS_REVIEW_HOME=$temp
            $runtime=New-Item -ItemType Directory -Path (Join-Path $temp 'runtime') -Force
            $env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE=Join-Path $runtime.FullName 'progress-test.json'
            Add-EvidencePageCapture @{} (Join-Path $temp 'pagina-metadados.txt') $page $captures
            $events=@(Get-Content ([IO.Path]::ChangeExtension($env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE,'.events.jsonl'))|ForEach-Object{$_|ConvertFrom-Json})
            $event=@($events|Where-Object{$_.PSObject.Properties['stage']})[0]
            Assert ($event.status -eq 'completed' -and $event.stage -eq 'Captura de evidencia do AD concluida') 'Captura concluida nao gerou evento'
            $metric=@($events|Where-Object{$_.PSObject.Properties['metric']})[0]
            Assert ($metric.metric.kind -eq 'capture_ok' -and $metric.metric.system -eq 'windows') 'Captura nao gerou metrica numerica'
        }finally{
            $env:SENTINEL_ACCESS_REVIEW_HOME=$previousHome
            $env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE=$previousProgress
        }
        Assert (($captures[0]|ConvertTo-Json -Depth 4 -Compress) -match '"RegistrosExibidos":\[1\]') 'Indice unico precisa continuar sendo array JSON'
        function Save-EvidenceScreen {param($State,$Path) throw 'OUTRA_JANELA_EM_PRIMEIRO_PLANO'}
        try{Add-EvidencePageCapture @{} (Join-Path $temp 'nao-gravado.txt') $page $captures;throw 'ERRO_ESPERADO_AUSENTE'}catch{
            $partial=@(Get-PartialEvidenceImages $_)
            Assert ($partial.Count -eq 1 -and $partial[0].Arquivo -eq 'pagina-metadados.txt') 'Falha na pagina seguinte perdeu capturas anteriores'
        }
    }
    # Reutilizar cache de uma consulta incompleta nao pode transforma-la em sucesso.
    function Get-ADGroupMember{[CmdletBinding()]param($Identity,$Server) throw 'TEXTO_BRUTO_NAO_EXPORTAR'}
    $failed=New-PilotContext;$failed.DomainSID=$script:sid;$failed.DomainDN=$script:dn;$failed.Server='DC.TESTE.invalid'
    foreach($g in @($script:admin,$script:builtin,$script:support)){$failed.Catalog[$g.DistinguishedName]=$g;$failed.Names[$g.SID.Value]=$g}
    $null=@(Get-ExpandedMembers $failed $script:admin)
    Assert $failed.MembershipIncomplete 'Falha nao sinalizada'
    $null=@(Get-ExpandedMembers $failed $script:admin)
    Assert $failed.MembershipIncomplete 'Cache apagou incompletude'
    Assert (($failed.Issues|ConvertTo-Json -Depth 4) -notmatch 'TEXTO_BRUTO_NAO_EXPORTAR') 'Erro bruto vazou'
    Write-Output 'Testes OK: cores de rotulos/valores, renderizacao e quebras, cabecalho compacto, DN relativo, blocos completos/continuacoes, paginacao integral, membros primarios, ciclos/cache, grupos pais, ACL e falha sem screenshot. Nenhum AD ou GUI acessado.'
}finally{
    $resolved=[IO.Path]::GetFullPath($temp)
    $prefix=[IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')+'\PILOTO-AD-TESTE-'
    if($resolved.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase) -and (Test-Path -LiteralPath $resolved)){Remove-Item -LiteralPath $resolved -Recurse -Force}
}
