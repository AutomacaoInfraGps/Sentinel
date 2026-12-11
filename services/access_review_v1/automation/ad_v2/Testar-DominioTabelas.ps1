$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Coletar-PilotoAD.ps1')
function Assert($Condition,[string]$Message){if(-not $Condition){throw $Message}}
$property='e45795b2-9455-11d1-aebd-0000f80367c1'
Assert ((Get-AclScopeName @{} $property 'Direito/propriedade') -eq $script:KnownAclNames[$property]) 'Conjunto de propriedades padrao nao resolvido'
Assert ((Get-AclScopeName @{} $property 'Direito/propriedade' @{$property='Nome do catalogo real'}) -eq 'Nome do catalogo real') 'Catalogo do AD deve prevalecer sobre nomes padrao'
$custom='11111111-1111-1111-1111-111111111111'
Assert ((Get-AclScopeName @{} $custom 'Direito/propriedade' @{$custom='Propriedade personalizada'}) -eq 'Propriedade personalizada') 'Catalogo alternativo nao consultado'
Assert ((Get-AclScopeName @{} $property 'Classe descendente') -match $property) 'Conjunto de propriedades foi confundido com classe'
$dn='DC=TESTE,DC=invalid';$zero=[guid]::Empty.ToString()
$guids=@('1131f6aa-9c07-11d1-f79f-00c04fc2dcd2','1131f6ad-9c07-11d1-f79f-00c04fc2dcd2','89e95b76-444d-4c62-991a-0facbeda640c','1131f6ab-9c07-11d1-f79f-00c04fc2dcd2','1131f6ac-9c07-11d1-f79f-00c04fc2dcd2','1131f6ae-9c07-11d1-f79f-00c04fc2dcd2')
$rules=@(foreach($guid in $guids){[pscustomobject]@{Alvo=$dn;Classe='DOMINIO';Principal='Administrators';SIDPrincipal='S-1-5-32-544';Tipo='Allow';Direitos='ExtendedRight';Herdada=$false;Heranca='None';TipoObjeto=$guid;TipoObjetoHerdado=$zero}})
Assert (@($guids|ForEach-Object{Get-AclScopeName @{} $_ 'Direito'}|Sort-Object -Unique).Count -eq 6) 'Direitos distintos perderam identidade'
foreach($width in @(80,105,160)){
    $pages=@(Get-AuditTablePages $rules $width 35 $dn)
    Assert ((@($pages|ForEach-Object{$_.Registros}|Sort-Object -Unique) -join ',') -eq '1,2,3,4,5,6') 'Regras perdidas na tabela'
    $previous=0
    foreach($page in $pages){
        Assert ($page.Linhas.Count -le 35) 'Tabela excedeu altura'
        Assert (@($page.Linhas|Where-Object Length -gt $width).Count -eq 0) 'Tabela excedeu largura'
        Assert ($page.Inicio -eq $previous+1 -and $page.Fim-$page.Inicio+1 -eq $page.Linhas.Count) 'Cobertura das paginas divergente'
        Assert (@($page.Linhas|Where-Object{$_ -eq 'Principal: Administrators'}).Count -eq 1) 'Principal ausente/repetido no contexto'
        Assert (($page.Linhas -join '|') -match 'SIDPrincipal: S-1-5-32-544') 'SID sumiu da tela'
        Assert (($page.Linhas -join '|') -match 'Classe: DOMINIO') 'Classe sumiu da tela'
        $previous=$page.Fim
    }
}
$unknown='aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
& {
    $ctxAcl=New-PilotContext;$ctxAcl.DomainDN='DC=OUTRO,DC=invalid'
    $targetAcl='OU=Unidades de Negocio,'+$ctxAcl.DomainDN
    $cacheAcl=@{}
    $cacheAcl[$targetAcl]=@(1..125|ForEach-Object{
        $row=$rules[0].PSObject.Copy();$row.Alvo=$targetAcl;$row.Classe='OU_GERAL'
        $row.Principal='Principal '+($_ % 4);$row.SIDPrincipal='S-1-5-21-1-2-3-'+(1000+($_ % 4))
        $row.Tipo=if($_ % 3 -eq 0){'Deny'}else{'Allow'}
        $row.Direitos='ReadProperty';$row.Herdada=[bool]($_ % 2)
        $row
    })
    $controlsAcl=[Collections.Generic.List[object]]::new()
    Add-GeneralAclControls $ctxAcl @($targetAcl,$targetAcl) $cacheAcl $controlsAcl
    Assert ($controlsAcl.Count -eq 1 -and $controlsAcl[0].Quantidade -eq 125) 'Visao geral repetiu o alvo ou filtrou regras de leitura/ACEs repetidas'
    Assert (@($controlsAcl[0].Registros|Where-Object Tipo -eq 'Deny').Count -gt 0) 'Visao geral perdeu negacoes'
    Assert (@($controlsAcl[0].Registros|Where-Object Herdada).Count -gt 0) 'Visao geral perdeu heranca'
    $pagesAcl=@(Get-AuditTablePages $controlsAcl[0].Registros 120 35 $ctxAcl.DomainDN)
    Assert ($pagesAcl.Count -gt 1) 'Visao geral longa nao foi paginada'
    Assert ((@($pagesAcl|ForEach-Object{$_.Registros}|Sort-Object -Unique) -join ',') -eq ((1..125) -join ',')) 'Paginacao da visao geral perdeu entradas'
    Assert (@($pagesAcl|Where-Object{$_.Linhas.Count -gt 35}).Count -eq 0) 'Pagina da visao geral excedeu o console'
}
Assert ((Get-AclScopeName @{} $unknown 'Direito') -match $unknown) 'Referencia desconhecida foi escondida'
$member=[pscustomobject]@{Nome=('Pessoa longa '*12);Login='login.exemplo';Tipo='user';Origem='MEMBRO_DIRETO';GrupoOrigem='Grupo Exemplo';Caminho='Administrators > Grupo Exemplo';DN=('CN=Pessoa,'+$dn)}
$memberPages=@(Get-AuditTablePages @($member) 80 16 $dn)
Assert ($memberPages.Count -gt 1) 'Membro longo deveria continuar'
Assert (@($memberPages|Where-Object{@($_.Registros).Count -ne 1 -or $_.Registros[0] -ne 1}).Count -eq 0) 'Continuacao perdeu referencia do membro'
$short=$member.PSObject.Copy();$short.Nome='Pessoa exemplo'
$texts=(@(Get-AuditTablePages @($short) 160 40 $dn)|ForEach-Object{$_.Linhas}) -join '|'
foreach($term in @('Pessoa exemplo','login.exemplo','user','MEMBRO_DIRETO','GrupoOrigem: Grupo Exemplo','Caminho: Administrators > Grupo Exemplo','DN: CN=Pessoa')){Assert ($texts -match [regex]::Escape($term)) 'Tabela de membros perdeu campo'}

$compactMembers=@(1..34|ForEach-Object{
    [pscustomobject]@{Nome=('GGS_Suporte_{0:D2}' -f $_);Login=('GGS_Suporte_{0:D2}' -f $_);Tipo='group';Origem='MEMBRO_DIRETO';GrupoOrigem='GGS_Bloqueio_OU_Exemplo';Caminho='GGS_Bloqueio_OU_Exemplo';DN=('CN=GGS_Suporte_{0:D2},OU=Grupos,{1}' -f $_,$dn);Situacao='Grupo (Enabled nao se aplica)';ModoMembros='DIRETOS_BLOQUEIO'}
})
foreach($width in @(80,120,160)){
    $pages=@(Get-AuditTablePages $compactMembers $width 39 $dn)
    Assert ((@($pages|ForEach-Object{$_.Registros}|Sort-Object -Unique) -join ',') -eq ((1..34) -join ',')) 'Compactacao perdeu membros'
    foreach($page in $pages){
        Assert ($page.Linhas.Count -le 39 -and @($page.Linhas|Where-Object Length -gt $width).Count -eq 0) 'Compactacao excedeu area'
        $screen=$page.Linhas -join ''
        foreach($term in @('MEMBRO_DIRETO','Grupo (Enabled nao se aplica)','Nome=Login','GrupoOrigem/Caminho: GGS_Bloqueio_OU_Exemplo','OU=Grupos')){Assert ($screen.Contains($term)) ('Campo comum ausente da continuacao: '+$term)}
        foreach($line in $page.Estilos){Assert ((($line.Partes|ForEach-Object{$_.Texto}) -join '') -ceq $line.Texto) 'Cores mudaram texto da tabela'}
    }
    $screen=($pages|ForEach-Object{$_.Linhas}) -join '|'
    foreach($n in 1..34){Assert ($screen.Contains(('CN=GGS_Suporte_{0:D2}' -f $n))) 'RDN perdido na tabela compacta'}
    if($width -eq 120){Assert ($pages.Count -le 2) 'Lista de 34 grupos nao foi compactada'}
}
$different=$compactMembers[0].PSObject.Copy();$different.Nome='Nome distinto';$different.DN='CN=Outro,OU=Externa,DC=OUTRO,DC=invalid'
$screen=(@(Get-AuditTablePages @($different,$compactMembers[1]) 120 39 $dn)|ForEach-Object{$_.Linhas}) -join '|'
foreach($term in @('Nome distinto','GGS_Suporte_01','OU=Externa','DC=OUTRO','DC=invalid')){Assert ($screen.Contains($term)) 'Nome distinto ou DN externo perdido'}
Assert (-not $screen.Contains('Nome=Login')) 'Nomes diferentes foram combinados'
$link=[pscustomobject]@{Regional=('OU=Exemplo,'+$dn);Grupo='GGS_Suporte_Exemplo';SIDGrupo='S-1-5-21-1-2-3-1000';Vinculo='Delegacao herdada da OU superior';LocalizacaoGrupo=('CN=GGS_Suporte_Exemplo,OU=Grupos,'+$dn);OUReferenciaRegras=('OU=Estado,'+$dn);RegrasNoAlvo=3;RegrasDenyNoAlvo=2;Bloqueio='Direitos: ReadProperty; Heranca: None; Especifica: Todas; Aplicacao: Objeto'}
$blocks=@(Get-EvidenceBlocks @($link) 120 $dn)
$screen=$blocks[0].Linhas -join '|'
foreach($term in @('Campo','Informação','Delegacao herdada da OU superior','CN=GGS_Suporte_Exemplo,OU=Grupos','OU=Estado','Direitos: ReadProperty','Heranca: None','Especifica: Todas','Aplicacao: Objeto')){Assert ($screen.Contains($term)) 'Tabela de vinculo perdeu campo'}
Assert ($screen -notmatch 'Regras no alvo|Regras Deny') 'Contagens removidas ainda aparecem na tela'
foreach($line in $blocks[0].Estilos){
    Assert (@([regex]::Matches($line.Texto,'Direitos:|Heranca:|Especifica:|Aplicacao:')).Count -le 1) 'Detalhes do bloqueio continuam na mesma linha'
}
foreach($line in $blocks[0].Estilos){Assert ((($line.Partes|ForEach-Object{$_.Texto}) -join '') -ceq $line.Texto) 'Cores mudaram texto do vinculo'}
Write-Output 'Testes OK: tabelas compactas, campos comuns repetidos, RDN/DN externo, nomes distintos, vinculos, regras distintas, SID/classe, continuacoes e referencias nao resolvidas. Sem AD/rede/GUI.'
