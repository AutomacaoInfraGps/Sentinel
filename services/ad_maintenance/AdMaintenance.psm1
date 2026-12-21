Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Get-InactivityDays {
    param($Timestamp, [datetime]$Now = (Get-Date))
    if ($null -eq $Timestamp -or [long]$Timestamp -le 0) { return $null }
    try { $date = [datetime]::FromFileTimeUtc([long]$Timestamp).ToLocalTime() }
    catch { return $null }
    if ($date.Date -gt $Now.Date) { return $null }
    return ($Now.Date - $date.Date).Days
}

function Test-PagerValid {
    param([AllowNull()][string]$Pager)
    return -not [string]::IsNullOrWhiteSpace($Pager)
}

function Get-ComputerDecision {
    param($Computer, $Config, [datetime]$Now = (Get-Date))
    if (Test-MicrosoftHostname $Computer.Name) {
        $hours = Get-ComputerAgeHours $Computer $Now
        if ($null -eq $hours -or $hours -le 6) { return $null }
    }
    $days = Get-InactivityDays $Computer.lastLogonTimestamp $Now
    if ($null -ne $days -and $days -ge 90) { return 'DeleteInactiveComputer' }
    return $null
}

function Test-MicrosoftHostname {
    param([string]$Name)
    return $Name -match '^DESKTOP-[A-Z0-9]{7}$'
}

function Get-ComputerAgeHours {
    param($Computer, [datetime]$Now = (Get-Date))
    if ($null -eq $Computer.PSObject.Properties['whenCreated'] -or $null -eq $Computer.whenCreated) { return $null }
    $created = $Computer.whenCreated
    if ($created -is [datetimeoffset]) { $created = $created.UtcDateTime }
    if ($created -isnot [datetime]) { return $null }
    if ($created.Year -lt 1601 -or $created.ToUniversalTime() -gt $Now.ToUniversalTime()) { return $null }
    return ($Now.ToUniversalTime() - $created.ToUniversalTime()).TotalHours
}

function Get-UnifiedComputerDisposition {
    param($Computer, $Config, [string]$ReviewContainerDN, [datetime]$Now = (Get-Date))
    $inReview = (Get-DnParent $Computer.DistinguishedName).Equals($ReviewContainerDN,[StringComparison]::OrdinalIgnoreCase)
    if (-not $inReview -and $Computer.Name -notlike 'DESKTOP-*') { return 'OutOfScope' }
    if (Test-MicrosoftHostname $Computer.Name) {
        $hours = Get-ComputerAgeHours $Computer $Now
        if ($null -eq $hours) { return 'CreationUnknown' }
        if ($hours -le 6) { return 'GracePeriod' }
        return 'DeleteMicrosoftHostname'
    }
    if ($inReview -and $Config.HostnamePattern -and $Computer.Name -cmatch $Config.HostnamePattern) { return 'RegionalPending' }
    return 'UnknownHostname'
}

function Get-UnifiedComputers {
    param([string]$Server, [string]$DomainDN, [switch]$IncludeAll, [ref]$TotalCount, [ref]$BaselineEvidence, [string]$ReviewContainerDN)
    if (-not $DomainDN.StartsWith('DC=',[StringComparison]::OrdinalIgnoreCase)) { throw 'Raiz do dominio invalida.' }
    if (-not $IncludeAll -and (-not $ReviewContainerDN -or -not $ReviewContainerDN.EndsWith(','+$DomainDN,[StringComparison]::OrdinalIgnoreCase))) { throw 'Pasta de pendencias invalida.' }
    $directChild = New-Object regex ('^CN=(?:\\.|[^\\,])+,' + [regex]::Escape($ReviewContainerDN) + '$'), 'IgnoreCase,CultureInvariant'
    if ($null -ne $TotalCount) { $TotalCount.Value=0 }
    if ($null -ne $BaselineEvidence) { $BaselineEvidence.Value=New-Object 'Collections.Generic.List[object]' }
    Get-ADComputer -Server $Server -SearchBase $DomainDN -SearchScope Subtree -Filter '*' `
        -Properties lastLogonTimestamp,whenCreated,adminCount,ProtectedFromAccidentalDeletion,userAccountControl,DNSHostName -ErrorAction Stop |
        Where-Object {
            if ($null -ne $TotalCount) { $TotalCount.Value=$TotalCount.Value+1 }
            if (Test-IgnoredContainer $_.DistinguishedName) { return $false }
            if ($null -ne $BaselineEvidence) { $BaselineEvidence.Value.Add($_) }
            $IncludeAll -or $_.Name -like 'DESKTOP-*' -or $directChild.IsMatch($_.DistinguishedName)
        }
}

function Test-ProtectedObject {
    param($Object, $Config)
    if (Test-IgnoredContainer $Object.DistinguishedName) { return $true }
    if ($Object.ProtectedFromAccidentalDeletion -or $Object.adminCount -eq 1) { return $true }
    # SERVER_TRUST_ACCOUNT protects writable DCs; PARTIAL_SECRETS_ACCOUNT
    # protects RODCs, whose account uses WORKSTATION_TRUST_ACCOUNT instead.
    if ($Object.ObjectClass -eq 'computer' -and (([int]$Object.userAccountControl -band (8192 -bor 67108864)) -ne 0)) { return $true }
    if ([string]$Object.ObjectGUID -in @($Config.ExcludedGuids)) { return $true }
    foreach ($dn in $Config.ExcludedOUs) {
        if ($Object.DistinguishedName.Equals($dn, [StringComparison]::OrdinalIgnoreCase) -or
            $Object.DistinguishedName.EndsWith(',' + $dn, [StringComparison]::OrdinalIgnoreCase)) { return $true }
    }
    return $false
}

function Test-IgnoredContainer {
    param([string]$DistinguishedName)
    if ($DistinguishedName.IndexOf('Demitidos',[StringComparison]::OrdinalIgnoreCase) -lt 0 -and
        $DistinguishedName.IndexOf('Block_Rev_Acesso',[StringComparison]::OrdinalIgnoreCase) -lt 0) { return $false }
    $parts=[regex]::Matches($DistinguishedName,'(?:\\.|[^\\,])+')
    for ($i=1; $i -lt $parts.Count; $i++) {
        if ($parts[$i].Value -match '^(?:OU|CN)=(Demitidos|Block_Rev_Acessos?)$') { return $true }
    }
    return $false
}

function Write-MaintenanceEvent {
    param([string]$Path, $Event)
    $bytes = [Text.Encoding]::UTF8.GetBytes(($Event | ConvertTo-Json -Depth 12 -Compress) + "`n")
    $stream = [IO.File]::Open($Path, [IO.FileMode]::Append, [IO.FileAccess]::Write, [IO.FileShare]::Read)
    try { $stream.Write($bytes, 0, $bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
}

function Get-ReviewContainerDN {
    param([string]$Server, [string]$DomainDN)
    if (-not $DomainDN.StartsWith('DC=',[StringComparison]::OrdinalIgnoreCase)) { throw 'Raiz do dominio invalida.' }
    $roots=@(Get-ADObject -LDAPFilter '(&(name=Regionais)(|(objectClass=organizationalUnit)(objectClass=container)))' -SearchBase $DomainDN -SearchScope OneLevel -Server $Server -ErrorAction Stop)
    if ($roots.Count -ne 1) { throw 'Raiz Regionais ausente ou ambigua.' }
    $folders=@(Get-ADObject -LDAPFilter '(&(name=Computadores)(|(objectClass=organizationalUnit)(objectClass=container)))' -SearchBase $roots[0].DistinguishedName -SearchScope OneLevel -Server $Server -ErrorAction Stop)
    $review=@($folders | Where-Object { (Get-DnParent $_.DistinguishedName) -ieq $roots[0].DistinguishedName })
    if ($review.Count -ne 1) { throw 'Pasta Regionais/Computadores ausente ou ambigua.' }
    return [string]$review[0].DistinguishedName
}

function Get-DnParent {
    param([string]$DistinguishedName)
    for ($index=0; $index -lt $DistinguishedName.Length; $index++) {
        if ($DistinguishedName[$index] -eq '\') { $index++; continue }
        if ($DistinguishedName[$index] -eq ',') { return $DistinguishedName.Substring($index + 1) }
    }
    return ''
}

function Get-ComputersInReviewContainer {
    param([string]$Server, [string]$ContainerDN)
    if (-not $ContainerDN) { throw 'Pasta de pendencias invalida.' }
    Get-ADComputer -Server $Server -SearchBase $ContainerDN -SearchScope OneLevel -Filter '*' `
        -Properties lastLogonTimestamp,whenCreated,adminCount,ProtectedFromAccidentalDeletion,userAccountControl,DNSHostName -ErrorAction Stop
}

Export-ModuleMember -Function *
