Set-StrictMode -Version Latest

function Get-AclScopeName($Names,[string]$Guid,[string]$Kind) {
    if(-not $Guid){return 'Não informado na coleta'}
    if($Guid -eq '00000000-0000-0000-0000-000000000000'){
        if($Kind -eq 'Classe descendente'){return 'Sem filtro de classe'}
        return 'Sem filtro de direito/propriedade'
    }
    $key=$Guid.ToLowerInvariant()
    if($Names.ContainsKey($key) -and $Names[$key]){return $Names[$key]}
    # Direitos padrao usados tambem na leitura de resultados anteriores/offline.
    $known=@{
        '1131f6aa-9c07-11d1-f79f-00c04fc2dcd2'='Replicar alterações do diretório'
        '1131f6ad-9c07-11d1-f79f-00c04fc2dcd2'='Replicar todas as alterações do diretório'
        '89e95b76-444d-4c62-991a-0facbeda640c'='Replicar alterações no conjunto filtrado'
        '1131f6ab-9c07-11d1-f79f-00c04fc2dcd2'='Sincronizar replicação'
        '1131f6ac-9c07-11d1-f79f-00c04fc2dcd2'='Gerenciar topologia de replicação'
        '1131f6ae-9c07-11d1-f79f-00c04fc2dcd2'='Sincronizar segredos de replicação somente leitura'
        '00299570-246d-11d0-a768-00aa006e0529'='Redefinir senha'
        'bf9679c0-0de6-11d0-a285-00aa003049e2'='Atributo member (associação de grupo)'
    }
    if($known.ContainsKey($key)){return $known[$key]}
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
