#requires -Version 5.1
# Synthetic AD and WEC doubles: no corporate services are contacted.
$ErrorActionPreference = 'Stop'
$target = Join-Path $PSScriptRoot '..\..\scripts\Sincronizar-AlertAD-Autenticacoes.ps1'
$testDir = Join-Path ([IO.Path]::GetTempPath()) ('alertad-wef-' + [Guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($testDir)
$originalComputer = $env:COMPUTERNAME
$domainSid = 'S-1-5-21-1000000000-2000000000-3000000000'

function Assert($Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}
function New-TestUser($Sam, $Rid, $Upn, $Enabled = $true) {
    [pscustomobject]@{ SamAccountName = $Sam; SID = [pscustomobject]@{ Value = "$domainSid-$Rid" }; UserPrincipalName = $Upn; Enabled = $Enabled }
}
function Import-Module { param($Name, $ErrorAction) Assert ($Name -eq 'ActiveDirectory') 'Unexpected module' }
function Get-ADDomain {
    param($Identity, $Server, $ErrorAction)
    [pscustomobject]@{ DomainSID = [pscustomobject]@{ Value = $domainSid }; NetBIOSName = 'GALAXIA'; DNSRoot = 'Galaxia.local' }
}
function Get-ADUser {
    param($SearchBase, $SearchScope, $Filter, $Server, $ErrorAction, $Identity, $LDAPFilter)
    if ($global:AlertADTest.FailAD) { throw 'Synthetic AD failure' }
    if ($SearchBase) {
        Assert ($SearchScope -eq 'Subtree') 'OU children must be included'
        if (-not $global:AlertADTest.EmptyOU) { $global:AlertADTest.Users }
    } elseif ($Identity) {
        $global:AlertADTest.Admin
    } elseif ($LDAPFilter) {
        Assert ($LDAPFilter -notmatch 'primaryGroupID=544') 'Builtin SID cannot be a domain primaryGroupID'
        $global:AlertADTest.Primary
    }
}
function Get-ADGroup {
    param($Filter, $Server, $ErrorAction)
    [pscustomobject]@{ Name = 'Domain Admins'; SID = [pscustomobject]@{ Value = "$domainSid-512" } }
    [pscustomobject]@{ Name = 'Administrators'; SID = [pscustomobject]@{ Value = 'S-1-5-32-544' } }
}
function Get-ADGroupMember {
    param($Identity, [switch]$Recursive, $Server, $ErrorAction)
    Assert $Recursive 'Nested members must be included'
    if ($global:AlertADTest.Foreign) {
        [pscustomobject]@{ objectClass = 'foreignSecurityPrincipal' }
    } else {
        [pscustomobject]@{ objectClass = 'user'; SID = $global:AlertADTest.Admin.SID }
    }
}
function wecutil.exe {
    param($Verb, $Id, $Format)
    $global:LASTEXITCODE = 0
    switch ($Verb) {
        'gs' {
            if ($Id -eq 'AlertasAD_GruposDeRisco') { $global:AlertADTest.Base }
            elseif ($Id -eq 'AlertAD-Autenticacoes') { $global:AlertADTest.Current }
            else { throw 'Unexpected subscription' }
        }
        'es' { if ($global:AlertADTest.Exists) { 'AlertAD-Autenticacoes' } }
        'cs' {
            $global:AlertADTest.Creates++
            if ($global:AlertADTest.FailWEC) { $global:LASTEXITCODE = 5; return }
            $global:AlertADTest.Current = [IO.File]::ReadAllText($Id)
        }
        'ss' {
            $global:AlertADTest.Updates++
            Assert ($Id.StartsWith('/c:')) 'Update must use XML file'
            if ($global:AlertADTest.FailWEC) { $global:LASTEXITCODE = 5; return }
            $global:AlertADTest.Current = [IO.File]::ReadAllText($Id.Substring(3))
        }
        default { throw 'Unexpected WEC mutation' }
    }
}
function Invoke-Sync([switch]$Apply) {
    & $target -ArquivoXml (Join-Path $testDir 'subscription.xml') -Aplicar:$Apply | Out-Null
}
function Assert-Fails([scriptblock]$Action, [string]$Expected) {
    $message = ''
    try { & $Action } catch { $message = $_.Exception.Message }
    Assert ($message -like "*$Expected*") "Expected failure '$Expected', got '$message'"
}
function Test-Match($Id, $Fields) {
    $event = [xml]"<Event><System><EventID>$Id</EventID></System><EventData/></Event>"
    foreach ($key in $Fields.Keys) {
        $data = $event.CreateElement('Data')
        $data.SetAttribute('Name', $key)
        $data.InnerText = $Fields[$key]
        [void]$event.SelectSingleNode('/Event/EventData').AppendChild($data)
    }
    foreach ($select in $global:AlertADTest.Query.QueryList.Query.Select) {
        if ($event.SelectNodes($select.InnerText).Count -gt 0) { return $true }
    }
    return $false
}

try {
    $env:COMPUTERNAME = 'RIGEL'
    $global:AlertADTest = @{
        Users = @((New-TestUser 'svc.test' 1101 'alias.test@Galaxia.local'),
                  (New-TestUser 'disabled.test' 1102 'disabled.test@Galaxia.local' $false),
                  (New-TestUser 'logistica01' 1103 'logistica01@Galaxia.local'))
        Admin = (New-TestUser 'svc.test' 1101 'alias.test@Galaxia.local')
        Primary = (New-TestUser 'primary.admin' 1104 'primary.admin@Galaxia.local')
        Base = '<Subscription xmlns="http://schemas.microsoft.com/2006/03/windows/events/subscription"><SubscriptionId>AlertasAD_GruposDeRisco</SubscriptionId><SubscriptionType>SourceInitiated</SubscriptionType><Description>synthetic</Description><Enabled>true</Enabled><Query><![CDATA[<QueryList/>]]></Query><ReadExistingEvents>false</ReadExistingEvents><AllowedSourceDomainComputers>synthetic-original-acl</AllowedSourceDomainComputers><LogFile>ForwardedEvents</LogFile></Subscription>'
        Creates = 0; Updates = 0; Exists = $false
    }
    Invoke-Sync
    Assert ($global:AlertADTest.Creates -eq 0 -and $global:AlertADTest.Updates -eq 0) 'Preview cannot mutate WEC'
    Assert (-not (Test-Path (Join-Path $testDir 'contas-escopo.json'))) 'Preview is not effective scope'
    $inventory = Get-Content -Raw (Join-Path $testDir 'contas-escopo.previa.json') | ConvertFrom-Json
    Assert ($inventory.contas.Count -eq 2) 'Active-only scope, SID deduplication, exclusions or primary group failed'
    Assert (@($inventory.contas | Where-Object { -not $_.Enabled }).Count -eq 0) 'Disabled OU accounts must be excluded'
    $config = [xml][IO.File]::ReadAllText((Join-Path $testDir 'subscription.xml'))
    Assert ($config.Subscription.AllowedSourceDomainComputers -eq 'synthetic-original-acl') 'Source ACL changed'
    $global:AlertADTest.Query = [xml]$config.Subscription.Query.InnerText
    foreach ($id in @(4624, 4625)) {
        Assert (Test-Match $id @{TargetUserName='SVC.TEST';TargetDomainName='GALAXIA'}) 'Domain logon missing'
        Assert (Test-Match $id @{TargetUserName='alias.test@Galaxia.local'}) 'UPN logon missing'
        Assert (Test-Match $id @{TargetUserSid="$domainSid-1101"}) 'SID logon missing'
        Assert (-not (Test-Match $id @{TargetUserName='svc.test';TargetDomainName='OTHER'})) 'Other domain included'
    }
    foreach ($id in @(4768, 4771, 4776, 4740, 4767)) {
        Assert (Test-Match $id @{TargetUserName='alias.test'}) 'DC alias missing'
        Assert (-not (Test-Match $id @{TargetUserName='logistica01'})) 'Excluded account included'
        Assert (-not (Test-Match $id @{TargetUserName='disabled.test'})) 'Disabled OU account included'
        Assert (-not (Test-Match $id @{TargetUserName='unmonitored'})) 'Unmonitored account included'
    }
    Assert (-not (Test-Match 4728 @{TargetUserName='svc.test'})) 'Group-change event included'

    Invoke-Sync -Apply
    Assert ($global:AlertADTest.Creates -eq 1) 'New subscription not created'
    $global:AlertADTest.Exists = $true
    Invoke-Sync -Apply
    Assert ($global:AlertADTest.Updates -eq 0) 'Unchanged query updated'
    $existingConfig = [xml]$global:AlertADTest.Current
    $existingConfig.Subscription.Description = 'existing-settings-must-survive'
    $existingConfig.Subscription.AllowedSourceDomainComputers = 'existing-acl-must-survive'
    $global:AlertADTest.Current = $existingConfig.OuterXml
    $global:AlertADTest.Users += New-TestUser 'new.service' 1105 'new.service@Galaxia.local'
    Invoke-Sync -Apply
    Assert ($global:AlertADTest.Updates -eq 1) 'New account not synchronized'
    $updatedConfig = [xml]$global:AlertADTest.Current
    Assert ($updatedConfig.Subscription.Description -eq 'existing-settings-must-survive') 'Update changed description'
    Assert ($updatedConfig.Subscription.AllowedSourceDomainComputers -eq 'existing-acl-must-survive') 'Update changed source ACL'
    $effective = [IO.File]::ReadAllText((Join-Path $testDir 'contas-escopo.json'))
    $global:AlertADTest.Users += New-TestUser 'another.service' 1106 'another.service@Galaxia.local'
    $global:AlertADTest.FailWEC = $true
    Assert-Fails { Invoke-Sync -Apply } 'Falha ao aplicar'
    Assert ($effective -eq [IO.File]::ReadAllText((Join-Path $testDir 'contas-escopo.json'))) 'WEC failure overwrote effective scope'
    $global:AlertADTest.FailWEC = $false
    $global:AlertADTest.FailAD = $true
    $before = $global:AlertADTest.Updates
    Assert-Fails { Invoke-Sync -Apply } 'Synthetic AD failure'
    Assert ($global:AlertADTest.Updates -eq $before) 'AD failure changed WEC'
    $global:AlertADTest.FailAD = $false
    $global:AlertADTest.EmptyOU = $true
    Assert-Fails { Invoke-Sync -Apply } 'zero contas'
    $global:AlertADTest.EmptyOU = $false
    $global:AlertADTest.Foreign = $true
    Assert-Fails { Invoke-Sync -Apply } 'outro dominio'
    $global:AlertADTest.Foreign = $false
    $global:AlertADTest.Users = @((New-TestUser '12345' 1200 ''), (New-TestUser "svc.o'brien" 1201 'test&alias@Galaxia.local'))
    Invoke-Sync
    $edgeConfig = [xml][IO.File]::ReadAllText((Join-Path $testDir 'subscription.xml'))
    $global:AlertADTest.Query = [xml]$edgeConfig.Subscription.Query.InnerText
    Assert (Test-Match 4776 @{TargetUserName='12345'}) 'Single case variant was split into characters'
    Assert (Test-Match 4776 @{TargetUserName="svc.o'brien"}) 'XPath literal escaping failed'
    Assert (Test-Match 4625 @{TargetUserName='test&alias@Galaxia.local'}) 'XML escaping failed'
    $global:AlertADTest.Users[0].Enabled = $false
    $global:AlertADTest.Admin = New-TestUser 'disabled.admin' 1202 'disabled.admin@Galaxia.local' $false
    $global:AlertADTest.Primary = New-TestUser 'disabled.primary' 1203 'disabled.primary@Galaxia.local' $false
    Invoke-Sync -Apply
    $activeConfig = [xml]$global:AlertADTest.Current
    $global:AlertADTest.Query = [xml]$activeConfig.Subscription.Query.InnerText
    foreach ($sam in @('12345', 'disabled.admin', 'disabled.primary')) {
        Assert (-not (Test-Match 4776 @{TargetUserName=$sam})) 'Disabled account remains in filter'
    }
    $activeInventory = Get-Content -Raw (Join-Path $testDir 'contas-escopo.json') | ConvertFrom-Json
    Assert ($activeInventory.contas.Count -eq 1) 'Disabled admin or primary-group member remains in inventory'
    $env:COMPUTERNAME = 'NOT-RIGEL'
    Assert-Fails { Invoke-Sync -Apply } 'coletor RIGEL'
    Write-Host 'OK: scope, XPath, preview, create/update/no-change and failure preservation.'
} finally {
    $env:COMPUTERNAME = $originalComputer
    Remove-Variable AlertADTest -Scope Global -ErrorAction SilentlyContinue
    # Only the unique directory created by this test may be removed.
    $resolved = [IO.Path]::GetFullPath($testDir)
    $tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\') + '\'
    if ($resolved.StartsWith($tempRoot, [StringComparison]::OrdinalIgnoreCase) -and
        [IO.Path]::GetFileName($resolved).StartsWith('alertad-wef-')) {
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
