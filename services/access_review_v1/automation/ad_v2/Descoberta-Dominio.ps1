Set-StrictMode -Version Latest

$script:KnownAclNames = @{}
$catalog = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'assets/acl-right-names.json') -Raw -Encoding UTF8 | ConvertFrom-Json
foreach($entry in $catalog.PSObject.Properties){$script:KnownAclNames[$entry.Name]=$entry.Value}

function Get-AclScopeName($Names,[string]$Guid,[string]$Kind,$FallbackNames=@{}) {
    if(-not $Guid){return 'Não informado na coleta'}
    if($Guid -eq '00000000-0000-0000-0000-000000000000'){
        if($Kind -eq 'Classe descendente'){return 'Sem filtro de classe'}
        return 'Sem filtro de direito/propriedade'
    }
    $key=$Guid.ToLowerInvariant()
    if($Names.ContainsKey($key) -and $Names[$key]){return $Names[$key]}
    if($FallbackNames.ContainsKey($key) -and $FallbackNames[$key]){return $FallbackNames[$key]}
    if($Kind -ne 'Classe descendente' -and $script:KnownAclNames.ContainsKey($key)){return $script:KnownAclNames[$key]}
    # Nao confundir duas regras desconhecidas nem descartar seu alcance.
    return ($Kind+' não resolvido ['+$Guid+']')
}
function Initialize-AclNames($Context,$Root) {
    $q=@{Server=$Context.Server;ErrorAction='Stop'}
    try{
        foreach($o in @(Get-ADObject -SearchBase ('CN=Extended-Rights,'+$Root.configurationNamingContext) -SearchScope OneLevel -LDAPFilter '(objectClass=controlAccessRight)' -Properties rightsGuid,displayName @q)){
            if($o.rightsGuid){$Context.RightNames[([guid]$o.rightsGuid).ToString()]=''+$o.displayName}
        }
    }catch{$Context.Issues.Add([pscustomobject]@{Etapa='NOMES_DIREITOS';Alvo='Catalogo de direitos';Codigo=(Get-SafeError $_)})}
    try{
        foreach($o in @(Get-ADObject -SearchBase $Root.schemaNamingContext -SearchScope OneLevel -LDAPFilter '(schemaIDGUID=*)' -Properties schemaIDGUID,lDAPDisplayName @q)){
            if($o.schemaIDGUID){
                $guid=New-Object System.Guid (,[byte[]]$o.schemaIDGUID)
                $Context.SchemaNames[$guid.ToString()]=''+$o.lDAPDisplayName
            }
        }
    }catch{$Context.Issues.Add([pscustomobject]@{Etapa='NOMES_SCHEMA';Alvo='Schema';Codigo=(Get-SafeError $_)})}
}
function Get-DiscoveredRegionals([object[]]$OUs) {
    $children=@{}
    foreach($ou in $OUs){
        $parent=$ou.DistinguishedName -replace '^(?:\\.|[^,])+,',''
        if(-not $children.ContainsKey($parent)){$children[$parent]=@{}}
        $children[$parent][$ou.Name.ToLowerInvariant()]=$true
    }
    foreach($ou in ($OUs|Sort-Object DistinguishedName)){
        if(-not $children.ContainsKey($ou.DistinguishedName)){continue}
        $c=$children[$ou.DistinguishedName]
        if($c.ContainsKey('grupos') -and $c.ContainsKey('departamentos') -and ($c.ContainsKey('computadores') -or $c.ContainsKey('computador_monitoramento'))){
            [pscustomobject]@{Nome=$ou.Name;DN=$ou.DistinguishedName;Regra='Grupos + Departamentos + Computadores e/ou Computador_Monitoramento (filhos diretos)';Observacao='Classificacao estrutural; abrangencia de coleta definida pelo modo'}
        }
    }
}
