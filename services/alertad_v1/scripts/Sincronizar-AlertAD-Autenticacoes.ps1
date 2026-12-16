#requires -Version 5.1
[CmdletBinding()]
param(
    [switch]$Aplicar,
    [string]$ArquivoXml = 'C:\AlertAD-Test\contas-escopo\AlertAD-Autenticacoes.xml'
)

$ErrorActionPreference = 'Stop'
$assinaturaBase = 'AlertasAD_GruposDeRisco'
$assinaturaNova = 'AlertAD-Autenticacoes'
$dominioDns = 'Galaxia.local'
$ouSistemas = 'OU=Usuarios de Sistemas,OU=Galaxia,DC=Galaxia,DC=local'
$excluidas = @('logistica01', 'logistica02', 'logistica03')

if ($Aplicar -and $env:COMPUTERNAME -ine 'RIGEL') {
    throw 'A aplicacao deve ser executada no coletor RIGEL.'
}

function Read-Subscription([string]$Id) {
    $texto = @(& wecutil.exe gs $Id /f:xml)
    if ($LASTEXITCODE -ne 0) { throw "Falha ao ler a assinatura $Id (codigo $LASTEXITCODE)." }
    return [xml]($texto -join [Environment]::NewLine)
}

function ConvertTo-XPathLiteral([string]$Value) {
    if (-not $Value.Contains("'")) { return "'$Value'" }
    if (-not $Value.Contains('"')) { return '"' + $Value + '"' }
    throw 'Identificador com aspas simples e duplas: filtro nao alterado.'
}

function Get-NameVariants([string[]]$Names) {
    @($Names | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } |
        ForEach-Object { $_; $_.ToLowerInvariant(); $_.ToUpperInvariant() } |
        Sort-Object -Unique -CaseSensitive)
}

function New-DataMatch([string]$Field, [string[]]$Values) {
    (@($Values | ForEach-Object {
        "Data[@Name='$Field']=$(ConvertTo-XPathLiteral $_)"
    }) -join ' or ')
}

Import-Module ActiveDirectory -ErrorAction Stop
$dominio = Get-ADDomain -Identity $dominioDns -Server $dominioDns -ErrorAction Stop
$base = Read-Subscription $assinaturaBase
$ns = New-Object System.Xml.XmlNamespaceManager($base.NameTable)
$ns.AddNamespace('s', 'http://schemas.microsoft.com/2006/03/windows/events/subscription')
if ($base.SelectSingleNode('/s:Subscription/s:SubscriptionId', $ns).InnerText -ne $assinaturaBase) {
    throw 'A assinatura de origem nao corresponde ao nome esperado.'
}
if ($base.SelectSingleNode('/s:Subscription/s:SubscriptionType', $ns).InnerText -ne 'SourceInitiated') {
    throw 'A assinatura de origem deve ser SourceInitiated.'
}

$contas = @{}
function Add-Account($Conta) {
    if ($Conta.Enabled -ne $true) { return }
    if ($excluidas -contains $Conta.SamAccountName) { return }
    $sid = [string]$Conta.SID.Value
    if (-not $sid -or -not $Conta.SamAccountName) { throw 'Conta sem SID ou login: filtro nao alterado.' }
    $contas[$sid] = $Conta
}

$servico = @(Get-ADUser -SearchBase $ouSistemas -SearchScope Subtree -Filter * -Server $dominioDns -ErrorAction Stop)
if ($servico.Count -eq 0) { throw 'A OU de sistemas retornou zero contas: filtro nao alterado.' }
foreach ($conta in $servico) { Add-Account $conta }

$sidsAdministrativos = @(
    # Grupos administrativos do dominio e grupos locais dos DCs.
    512, 518, 519, 520, 526, 527 | ForEach-Object { "$($dominio.DomainSID.Value)-$_" }
    544, 548, 549, 550, 551, 552 | ForEach-Object { "S-1-5-32-$_" }
)
$grupos = @(Get-ADGroup -Filter "GroupCategory -eq 'Security'" -Server $dominioDns -ErrorAction Stop |
    Where-Object { $sidsAdministrativos -contains $_.SID.Value -or $_.Name -like 'GGS_Suporte*' })
if ($grupos.Count -eq 0) { throw 'Nenhum grupo administrativo encontrado: filtro nao alterado.' }

foreach ($grupo in $grupos) {
    $membros = @(Get-ADGroupMember -Identity $grupo.SID.Value -Recursive -Server $dominioDns -ErrorAction Stop)
    foreach ($membro in $membros) {
        if ($membro.objectClass -eq 'foreignSecurityPrincipal') {
            throw 'Membro de outro dominio exige resolucao explicita: filtro nao alterado.'
        }
        if ($membro.objectClass -ne 'user') { continue }
        Add-Account (Get-ADUser -Identity $membro.SID.Value -Server $dominioDns -ErrorAction Stop)
    }
}
# primaryGroupID nao aparece na enumeracao normal dos membros do grupo.
$primaryFilter = '(|' + (($grupos | Where-Object { $_.SID.Value.StartsWith($dominio.DomainSID.Value + '-') } | ForEach-Object {
    '(primaryGroupID=' + ($_.SID.Value -split '-')[-1] + ')'
}) -join '') + ')'
foreach ($conta in @(Get-ADUser -LDAPFilter $primaryFilter -Server $dominioDns -ErrorAction Stop)) {
    Add-Account $conta
}
if ($contas.Count -eq 0) { throw 'Escopo vazio depois das exclusoes: filtro nao alterado.' }

$queryDoc = New-Object System.Xml.XmlDocument
$queryList = $queryDoc.CreateElement('QueryList')
[void]$queryDoc.AppendChild($queryList)
$query = $queryDoc.CreateElement('Query')
$query.SetAttribute('Id', '0')
$query.SetAttribute('Path', 'Security')
[void]$queryList.AppendChild($query)

$domainValues = @(Get-NameVariants @($dominio.NetBIOSName, $dominio.DNSRoot))
foreach ($conta in @($contas.Values | Sort-Object SamAccountName)) {
    $samValues = @(Get-NameVariants @($conta.SamAccountName))
    $dcValues = @(Get-NameVariants @($conta.SamAccountName, $conta.UserPrincipalName, ($conta.UserPrincipalName -split '@')[0]))
    $qualifiedValues = @(Get-NameVariants @($conta.UserPrincipalName, "$($dominio.NetBIOSName)\$($conta.SamAccountName)"))
    $sidLiteral = ConvertTo-XPathLiteral $conta.SID.Value
    $sidMatch = "Data[@Name='TargetSid']=$sidLiteral or Data[@Name='TargetUserSid']=$sidLiteral"

    # Seletores curtos para respeitar o limite de expressoes do Windows Event Log.
    $definitions = @(
        @{ Events = 'EventID=4768 or EventID=4771 or EventID=4776 or EventID=4740 or EventID=4767'; Match = $sidMatch },
        @{ Events = 'EventID=4624 or EventID=4625'; Match = $sidMatch }
    )
    for ($i = 0; $i -lt $dcValues.Count; $i += 3) {
        $chunk = @($dcValues[$i..([Math]::Min($i + 2, $dcValues.Count - 1))])
        $definitions += @{ Events = 'EventID=4768 or EventID=4771 or EventID=4776 or EventID=4740 or EventID=4767'; Match = (New-DataMatch 'TargetUserName' $chunk) }
    }
    for ($i = 0; $i -lt $domainValues.Count; $i += 3) {
        $chunk = @($domainValues[$i..([Math]::Min($i + 2, $domainValues.Count - 1))])
        $domainMatch = New-DataMatch 'TargetDomainName' $chunk
        $definitions += @{ Events = 'EventID=4624 or EventID=4625'; Match = "($(New-DataMatch 'TargetUserName' $samValues)) and ($domainMatch)" }
    }
    for ($i = 0; $i -lt $qualifiedValues.Count; $i += 3) {
        $chunk = @($qualifiedValues[$i..([Math]::Min($i + 2, $qualifiedValues.Count - 1))])
        $definitions += @{ Events = 'EventID=4624 or EventID=4625'; Match = (New-DataMatch 'TargetUserName' $chunk) }
    }
    foreach ($definition in $definitions) {
        $select = $queryDoc.CreateElement('Select')
        $select.SetAttribute('Path', 'Security')
        $select.InnerText = "*[System[($($definition.Events))] and EventData[($($definition.Match))]]"
        [void]$query.AppendChild($select)
    }
}

$base.SelectSingleNode('/s:Subscription/s:SubscriptionId', $ns).InnerText = $assinaturaNova
$base.SelectSingleNode('/s:Subscription/s:Description', $ns).InnerText = 'AlertAD: autenticacoes das contas de sistemas e administrativas; inventario sincronizado do AD.'
$base.SelectSingleNode('/s:Subscription/s:Enabled', $ns).InnerText = 'true'
$base.SelectSingleNode('/s:Subscription/s:ReadExistingEvents', $ns).InnerText = 'false'
$queryNode = $base.SelectSingleNode('/s:Subscription/s:Query', $ns)
$queryNode.RemoveAll()
[void]$queryNode.AppendChild($base.CreateCDataSection($queryDoc.OuterXml))
$destino = [System.IO.Path]::GetFullPath($ArquivoXml)
if ([System.IO.Path]::GetExtension($destino) -ine '.xml') { throw 'O destino deve ser um arquivo .xml.' }
$pasta = [System.IO.Path]::GetDirectoryName($destino)
[void][System.IO.Directory]::CreateDirectory($pasta)
$base.Save($destino)
$inventario = [ordered]@{
    consultadoEmUtc = [DateTime]::UtcNow.ToString('o')
    assinatura = $assinaturaNova
    dominioDns = $dominio.DNSRoot
    dominioNetbios = $dominio.NetBIOSName
    ouSistemas = $ouSistemas
    grupos = @($grupos | Sort-Object Name | Select-Object Name, @{n='SID';e={$_.SID.Value}})
    contas = @($contas.Values | Sort-Object SamAccountName | Select-Object SamAccountName, UserPrincipalName, Enabled, @{n='SID';e={$_.SID.Value}})
}
$inventarioJson = $inventario | ConvertTo-Json -Depth 5
$inventarioPrevia = Join-Path $pasta 'contas-escopo.previa.json'
[System.IO.File]::WriteAllText($inventarioPrevia, $inventarioJson, (New-Object System.Text.UTF8Encoding($false)))

Write-Host "Contas unicas: $($contas.Count); grupos administrativos: $($grupos.Count)."
Write-Host "Configuracao gerada: $destino"
if (-not $Aplicar) {
    $contas.Values | Sort-Object SamAccountName | Select-Object SamAccountName, Enabled, UserPrincipalName
    return
}

$existentes = @(& wecutil.exe es)
if ($LASTEXITCODE -ne 0) { throw "Falha ao listar assinaturas (codigo $LASTEXITCODE)." }
if ($existentes -contains $assinaturaNova) {
    $atual = Read-Subscription $assinaturaNova
    $atualNs = New-Object System.Xml.XmlNamespaceManager($atual.NameTable)
    $atualNs.AddNamespace('s', $ns.LookupNamespace('s'))
    $filtroAtual = $atual.SelectSingleNode('/s:Subscription/s:Query', $atualNs).InnerText.Trim()
    if ($filtroAtual -eq $queryDoc.OuterXml) {
        [System.IO.File]::WriteAllText((Join-Path $pasta 'contas-escopo.json'), $inventarioJson, (New-Object System.Text.UTF8Encoding($false)))
        Write-Host 'Lista sem alteracoes; assinatura preservada.'
        return
    }
    # O arquivo evita o limite da linha de comando e conserva a configuracao atual.
    $atualQuery = $atual.SelectSingleNode('/s:Subscription/s:Query', $atualNs)
    $atualQuery.RemoveAll()
    [void]$atualQuery.AppendChild($atual.CreateCDataSection($queryDoc.OuterXml))
    $atual.Save($destino)
    & wecutil.exe ss ('/c:' + $destino)
} else {
    & wecutil.exe cs $destino
}
if ($LASTEXITCODE -ne 0) { throw "Falha ao aplicar a assinatura (codigo $LASTEXITCODE)." }
[System.IO.File]::WriteAllText((Join-Path $pasta 'contas-escopo.json'), $inventarioJson, (New-Object System.Text.UTF8Encoding($false)))
Write-Host 'Assinatura AlertAD-Autenticacoes aplicada.'
