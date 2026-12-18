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
    if ($Object.ObjectClass -eq 'computer' -and (([int]$Object.userAccountControl -band 8192) -ne 0)) { return $true }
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



function Get-RegionalStructure {
    param([string]$Server, [string]$DomainDN)
    if (-not $DomainDN.StartsWith('DC=',[StringComparison]::OrdinalIgnoreCase)) { throw 'Raiz do dominio invalida.' }
    $roots=@(Get-ADObject -LDAPFilter '(&(name=Regionais)(|(objectClass=organizationalUnit)(objectClass=container)))' -SearchBase $DomainDN -SearchScope OneLevel -Server $Server -ErrorAction Stop)
    if ($roots.Count -ne 1) { throw 'Raiz Regionais ausente ou ambigua.' }
    $regionalRoot=[string]$roots[0].DistinguishedName
    $folders=@(Get-ADObject -LDAPFilter '(&(name=Computadores)(|(objectClass=organizationalUnit)(objectClass=container)))' -SearchBase $regionalRoot -SearchScope Subtree -Server $Server -ErrorAction Stop)
    $groups=@(Get-ADGroup -LDAPFilter '(|(name=GGS_Suporte_*)(sAMAccountName=GGS_Suporte_*))' -Properties objectSid -SearchBase $DomainDN -SearchScope Subtree -Server $Server -ErrorAction Stop)
    $review=@($folders | Where-Object { (Get-DnParent $_.DistinguishedName) -ieq $regionalRoot })
    if ($review.Count -ne 1) { throw 'Pasta Regionais/Computadores ausente ou ambigua.' }
    [pscustomobject]@{RegionalRootDN=$regionalRoot; ReviewContainerDN=$review[0].DistinguishedName; Folders=$folders; Groups=$groups}
}

function Get-SupportGroupSid {
    param($Group)
    if ($Group.PSObject.Properties['SID'] -and $Group.SID) { return [string]$Group.SID }
    if ($Group.PSObject.Properties['objectSid'] -and $Group.objectSid) {
        if ($Group.objectSid -is [byte[]]) { return (New-Object Security.Principal.SecurityIdentifier($Group.objectSid,0)).Value }
        return [string]$Group.objectSid
    }
    return ''
}

function Get-RegionalAclBindings {
    param([string]$Server, [string]$RegionalDN, [object[]]$Groups)
    $regional=Get-ADObject -Identity $RegionalDN -Properties nTSecurityDescriptor -Server $Server -ErrorAction Stop
    if ($null -eq $regional.nTSecurityDescriptor) { throw 'Descritor de seguranca da regional indisponivel.' }
    $rules=@($regional.nTSecurityDescriptor.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]))
    $bySid=@{}
    foreach ($rule in $rules) {
        $sid=[string]$rule.IdentityReference
        if (-not $bySid.ContainsKey($sid)) { $bySid[$sid]=New-Object 'Collections.Generic.List[object]' }
        $bySid[$sid].Add($rule)
    }
    foreach ($group in $Groups) {
        $sid=Get-SupportGroupSid $group
        if (-not $sid -or -not $bySid.ContainsKey($sid)) { continue }
        $matching=@($bySid[$sid].ToArray() | Where-Object { [int]$_.ActiveDirectoryRights -ne 0 })
        if ($matching.Count -eq 0) { continue }
        $allow=@($matching | Where-Object AccessControlType -eq 'Allow')
        $deny=@($matching | Where-Object AccessControlType -eq 'Deny')
        [pscustomobject]@{Group=$group; GroupSid=$sid; RegionalDN=$RegionalDN; AllowRules=$allow.Count; DenyRules=$deny.Count;
            InheritedRules=@($matching | Where-Object IsInherited).Count;
            Rights=(@($matching | ForEach-Object { [string]$_.ActiveDirectoryRights } | Sort-Object -Unique) -join ' | ');
            Status=$(if ($deny.Count) { 'PermissaoNegadaOuMista' } elseif ($allow.Count) { 'RegionalIdentificada' } else { 'SemPermissaoAllow' })}
    }
}

function Get-RegionalGroups {
    param([string]$Server, [string]$DomainDN, [object[]]$ComputerEvidence, $Structure, [ref]$GroupDiagnostics)
    if (-not $DomainDN.StartsWith('DC=',[StringComparison]::OrdinalIgnoreCase)) { throw 'Raiz do dominio invalida.' }
    if ($null -eq $Structure) { $Structure=Get-RegionalStructure $Server $DomainDN }
    $regionalRoot=$Structure.RegionalRootDN
    $folders=$Structure.Folders
    $groups=$Structure.Groups
    if ($null -ne $GroupDiagnostics) { $GroupDiagnostics.Value=New-Object 'Collections.Generic.List[object]' }
    $regionalSet=@{}
    foreach ($folder in $folders) {
        $regionalDN=Get-DnParent $folder.DistinguishedName
        if ($regionalDN -ine $regionalRoot -and -not (Test-IgnoredContainer $folder.DistinguishedName)) { $regionalSet[$regionalDN]=$true }
    }
    $eligibleGroups=New-Object 'Collections.Generic.List[object]'
    $diagnostics=New-Object 'Collections.Generic.List[object]'
    foreach ($group in $groups) {
        if (Test-IgnoredContainer $group.DistinguishedName) { continue }
        $displayName=$group.SamAccountName
        if ($null -ne $group.PSObject.Properties['Name'] -and $group.Name) { $displayName=$group.Name }
        if ($displayName -ieq 'GGS_Suporte_Corporativo' -or $group.SamAccountName -ieq 'GGS_Suporte_Corporativo') {
            $diagnostics.Add([pscustomobject]@{Server=$Server; Name=$displayName; SamAccountName=$group.SamAccountName;
                GroupGuid=[string]$group.ObjectGUID; GroupSid=(Get-SupportGroupSid $group); DistinguishedName=$group.DistinguishedName;
                ParentDN=(Get-DnParent $group.DistinguishedName); RegionalDN=''; AccessSource='Security';
                AllowRules=0; DenyRules=0; InheritedRules=0; Rights=''; Status='IgnoradoInfra'})
            continue
        }
        $eligibleGroups.Add($group)
    }
    $groupsByParent=@{}
    foreach ($regionalDN in @($regionalSet.Keys | Sort-Object)) {
        $bindings=@(Get-RegionalAclBindings $Server $regionalDN $eligibleGroups.ToArray())
        foreach ($binding in $bindings) {
            $group=$binding.Group; $displayName=$group.SamAccountName
            if ($group.PSObject.Properties['Name'] -and $group.Name) { $displayName=$group.Name }
            $diagnostics.Add([pscustomobject]@{Server=$Server; Name=$displayName; SamAccountName=$group.SamAccountName;
                GroupGuid=[string]$group.ObjectGUID; GroupSid=$binding.GroupSid; DistinguishedName=$group.DistinguishedName;
                ParentDN=(Get-DnParent $group.DistinguishedName); RegionalDN=$regionalDN; AccessSource='Security';
                AllowRules=$binding.AllowRules; DenyRules=$binding.DenyRules; InheritedRules=$binding.InheritedRules;
                Rights=$binding.Rights; Status=$binding.Status})
            if ($binding.Status -ne 'RegionalIdentificada') { continue }
            if (-not $groupsByParent.ContainsKey($regionalDN)) { $groupsByParent[$regionalDN]=New-Object 'Collections.Generic.List[object]' }
            $groupsByParent[$regionalDN].Add($group)
        }
    }
    foreach ($group in $eligibleGroups) {
        if (@($diagnostics | Where-Object GroupGuid -eq ([string]$group.ObjectGUID)).Count) { continue }
        $displayName=$group.SamAccountName
        if ($group.PSObject.Properties['Name'] -and $group.Name) { $displayName=$group.Name }
        $diagnostics.Add([pscustomobject]@{Server=$Server; Name=$displayName; SamAccountName=$group.SamAccountName;
            GroupGuid=[string]$group.ObjectGUID; GroupSid=(Get-SupportGroupSid $group); DistinguishedName=$group.DistinguishedName;
            ParentDN=(Get-DnParent $group.DistinguishedName); RegionalDN=''; AccessSource='Security';
            AllowRules=0; DenyRules=0; InheritedRules=0; Rights=''; Status='SemRegionalAssociada'})
    }
    if ($null -ne $GroupDiagnostics) { $GroupDiagnostics.Value=$diagnostics }
    $layout=@{}
    foreach ($folder in $folders) {
        if (Test-IgnoredContainer $folder.DistinguishedName) { continue }
        $parent=Get-DnParent $folder.DistinguishedName
        if ($parent -ieq $regionalRoot) { continue }
        $support=@()
        if ($groupsByParent.ContainsKey($parent)) { $support=@($groupsByParent[$parent].ToArray()) }
        $groupName=''
        if ($support.Count -eq 1) {
            $groupName=$support[0].SamAccountName
            if ($null -ne $support[0].PSObject.Properties['Name'] -and $support[0].Name) { $groupName=$support[0].Name }
        }
        $layout[$folder.DistinguishedName]=[pscustomobject]@{RegionalDN=$parent; ComputerFolderDN=$folder.DistinguishedName;
            GroupCount=$support.Count; GroupGuid=$(if ($support.Count -eq 1) { $support[0].ObjectGUID } else { $null });
            GroupName=$groupName}
    }
    $records=@{}
    $prefixPattern=New-Object regex '^([A-Z]{3})-', 'IgnoreCase,CultureInvariant'
    $parentPattern=New-Object regex '^(?:\\.|[^\\,])+,', 'CultureInvariant'
    foreach ($computer in $ComputerEvidence) {
        $match=$prefixPattern.Match([string]$computer.Name)
        $dn=[string]$computer.DistinguishedName
        if (-not $match.Success -or -not $dn.EndsWith(','+$regionalRoot,[StringComparison]::OrdinalIgnoreCase)) { continue }
        $parent=$parentPattern.Replace($dn,'',1)
        while ($parent -and -not $layout.ContainsKey($parent) -and $parent -ine $regionalRoot) {
            $next=$parentPattern.Replace($parent,'',1)
            if ($next -eq $parent) { break }
            $parent=$next
        }
        if (-not $layout.ContainsKey($parent)) { continue }
        $item=$layout[$parent]; $prefix=$match.Groups[1].Value.ToUpperInvariant()
        $key=$item.RegionalDN+'|'+$prefix
        if (-not $records.ContainsKey($key)) {
            $status=if ($item.GroupCount -eq 1) { 'Ready' } elseif ($item.GroupCount -gt 1) { 'AmbiguousGroup' } else { 'MissingGroup' }
            $records[$key]=[pscustomobject]@{Server=$Server; Prefix=$prefix; RegionalDN=$item.RegionalDN;
                ComputerFolderDN=$item.ComputerFolderDN; GroupGuid=$item.GroupGuid; GroupName=$item.GroupName; GroupCount=$item.GroupCount;
                GroupStatus=$status; PrefixStatus='Unique'; EvidenceCount=0; Status=$status}
        }
        $records[$key].EvidenceCount++
    }
    foreach ($folder in $layout.Values) {
        if (@($records.Values | Where-Object RegionalDN -eq $folder.RegionalDN).Count -eq 0) {
            $records[$folder.RegionalDN+'|']=[pscustomobject]@{Server=$Server; Prefix=''; RegionalDN=$folder.RegionalDN;
                ComputerFolderDN=$folder.ComputerFolderDN; GroupGuid=$folder.GroupGuid; GroupName=$folder.GroupName; GroupCount=$folder.GroupCount;
                GroupStatus=$(if ($folder.GroupCount -eq 1) { 'Ready' } elseif ($folder.GroupCount -gt 1) { 'AmbiguousGroup' } else { 'MissingGroup' });
                PrefixStatus='NoEvidence'; EvidenceCount=0; Status='NoEvidence'}
        }
    }
    foreach ($batch in @($records.Values | Where-Object { $_.Prefix } | Group-Object Prefix)) {
        if (@($batch.Group | Select-Object -ExpandProperty RegionalDN -Unique).Count -gt 1) {
            foreach ($record in $batch.Group) { $record.Status='AmbiguousPrefix'; $record.PrefixStatus='Ambiguous' }
        }
    }
    $records.Values | Sort-Object RegionalDN,Prefix
}

function Resolve-SharedRegionalSupport {
    param([object[]]$Records, [hashtable]$UserIndex, [object[]]$Catalog=@())
    $effective=New-Object 'Collections.Generic.List[object]'
    foreach ($record in $Records) { $effective.Add($record.PSObject.Copy()) }
    $cache=@{}
    if ($null -eq $UserIndex) { $UserIndex=@{} }
    foreach ($batch in @($effective.ToArray() | Where-Object { $_.Prefix -and $_.Status -in @('AmbiguousPrefix','AmbiguousGroup') } | Group-Object { $_.Server+'|'+$_.Prefix })) {
        if (@($batch.Group | Where-Object { $_.GroupStatus -notin @('Ready','AmbiguousGroup') }).Count) { continue }
        $candidateGuids=New-Object 'Collections.Generic.List[string]'
        $complete=$true
        foreach ($record in $batch.Group) {
            if ($record.GroupStatus -eq 'Ready' -and $record.GroupGuid) { $candidateGuids.Add([string]$record.GroupGuid); continue }
            $delegated=@($Catalog | Where-Object { $_.Server -ieq $record.Server -and $_.RegionalDN -ieq $record.RegionalDN -and $_.Status -eq 'RegionalIdentificada' })
            if ($delegated.Count -ne $record.GroupCount -or $delegated.Count -eq 0) { $complete=$false; break }
            foreach ($group in $delegated) { $candidateGuids.Add([string]$group.GroupGuid) }
        }
        if (-not $complete) { continue }
        $guids=@($candidateGuids.ToArray() | Sort-Object -Unique)
        $reference=$null; $equivalent=$true
        foreach ($groupGuid in $guids) {
            $key=$batch.Group[0].Server+'|'+$groupGuid
            if (-not $cache.ContainsKey($key)) {
                try { $cache[$key]=@(Get-SupportGroupEmails $groupGuid $batch.Group[0].Server $UserIndex) }
                catch { $cache[$key]=@() }
            }
            $emails=@($cache[$key])
            if ($emails.Count -eq 0) { $equivalent=$false; break }
            $signature=$emails -join "`n"
            if ($null -eq $reference) { $reference=$signature }
            elseif ($reference -cne $signature) { $equivalent=$false; break }
        }
        if (-not $equivalent) { continue }
        foreach ($record in $batch.Group) { $record.Status='SharedSupportAlias'; $record.PrefixStatus='SharedSupport' }
        $regionalCandidates=@($batch.Group.RegionalDN | Sort-Object -Unique)
        $names=@($Catalog | Where-Object { $_.Server -ieq $batch.Group[0].Server -and $_.GroupGuid -in $guids -and $_.Status -eq 'RegionalIdentificada' } | Select-Object -ExpandProperty Name -Unique)
        if ($names.Count -eq 0) { $names=@($batch.Group.GroupName | Sort-Object -Unique) }
        $effective.Add([pscustomobject]@{Server=$batch.Group[0].Server; Prefix=$batch.Group[0].Prefix;
            RegionalDN=$(if ($regionalCandidates.Count -eq 1) { $regionalCandidates[0] } else { '' });
            RegionalCandidates=$regionalCandidates; ComputerFolderDN='';
            GroupGuid=$guids[0]; SupportGroupGuids=$guids; GroupName=($names -join ' / ');
            GroupCount=$guids.Count; GroupStatus='Ready'; PrefixStatus='SharedSupport'; EvidenceCount=0; Status='Ready'})
    }
    $effective.ToArray()
}

function Write-RegionalBaseline {
    param([string]$Path, [object[]]$Records, [object[]]$Requests=@(), [object[]]$Catalog=@())
    $snapshot=@{Version=3; CollectedAtUtc=([datetime]::UtcNow.ToString('o')); Source='Regionais/*/Computadores/hostnames+Security/SID'; Entries=@($Records); Requests=@($Requests); GroupCatalog=@($Catalog)}
    $temporary=$Path+'.'+[guid]::NewGuid().ToString('N')+'.tmp'
    try {
        [IO.File]::WriteAllText($temporary,($snapshot | ConvertTo-Json -Depth 8),(New-Object Text.UTF8Encoding($false)))
        if ([IO.File]::Exists($Path)) { [IO.File]::Replace($temporary,$Path,[System.Management.Automation.Language.NullString]::Value) }
        else { [IO.File]::Move($temporary,$Path) }
    } finally { if ([IO.File]::Exists($temporary)) { [IO.File]::Delete($temporary) } }
}

function Read-RegionalDecisions {
    param([string]$StatePath)
    $path=Join-Path $StatePath 'regional-decisions.jsonl'
    if (Test-Path -LiteralPath $path) {
        Get-Content -LiteralPath $path -Encoding UTF8 | Where-Object { $_ } | ForEach-Object { $_ | ConvertFrom-Json }
    }
}

function Merge-RegionalDecisions {
    param([object[]]$Records, [object[]]$Catalog, [object[]]$Decisions)
    $effective=New-Object 'Collections.Generic.List[object]'
    foreach ($record in $Records) { $effective.Add($record.PSObject.Copy()) }
    foreach ($batch in @($Decisions | Group-Object { $_.Server.ToLowerInvariant()+'|'+$_.Prefix.ToUpperInvariant() })) {
        $decision=$batch.Group[-1]
        if (-not $decision.Active) { continue }
        $valid=@($Catalog | Where-Object { $_.Server -ieq $decision.Server -and $_.GroupGuid -eq $decision.GroupGuid -and
            $_.RegionalDN -ieq $decision.RegionalDN -and $_.Status -eq 'RegionalIdentificada' })
        $matching=@($effective | Where-Object { $_.Server -ieq $decision.Server -and $_.Prefix -ieq $decision.Prefix })
        # An invalid old decision must not silently fall back to another destination.
        foreach ($record in $matching) { $record.Status='DecisionInvalid' }
        if ($valid.Count -ne 1) {
            if ($matching.Count -eq 0) {
                $effective.Add([pscustomobject]@{Server=$decision.Server; Prefix=$decision.Prefix; RegionalDN=$decision.RegionalDN;
                    ComputerFolderDN=''; GroupGuid=$decision.GroupGuid; GroupName=''; GroupCount=0;
                    GroupStatus='MissingGroup'; PrefixStatus='Administrator'; EvidenceCount=0; Status='DecisionInvalid'})
            }
            continue
        }
        foreach ($record in $matching) { $record.Status='SupersededByDecision' }
        $effective.Add([pscustomobject]@{Server=$decision.Server; Prefix=$decision.Prefix; RegionalDN=$decision.RegionalDN;
            ComputerFolderDN=''; GroupGuid=$valid[0].GroupGuid; GroupName=$valid[0].Name; GroupCount=1;
            GroupStatus='Ready'; PrefixStatus='Administrator'; EvidenceCount=0; Status='Ready';
            ApprovedBy=$decision.ApprovedBy; ApprovedAtUtc=$decision.AtUtc})
    }
    $effective.ToArray()
}

function Get-RegionalResolutionRequests {
    param([object[]]$Records, [object[]]$Catalog, [object[]]$Decisions=@())
    foreach ($batch in @($Records | Where-Object { $_.Prefix } | Group-Object { $_.Server.ToLowerInvariant()+'|'+$_.Prefix })) {
        if (@($batch.Group | Where-Object Status -eq 'Ready').Count -eq 1) { continue }
        $server=$batch.Group[0].Server; $prefix=$batch.Group[0].Prefix
        $options=New-Object 'Collections.Generic.List[object]'
        foreach ($regionalDN in @($batch.Group.RegionalDN | Sort-Object -Unique)) {
            $groups=@($Catalog | Where-Object { $_.Server -ieq $server -and $_.RegionalDN -ieq $regionalDN -and $_.Status -eq 'RegionalIdentificada' } | Sort-Object GroupGuid)
            foreach ($group in $groups) {
                $options.Add([pscustomobject]@{OptionId=$options.Count+1; RegionalDN=$regionalDN; GroupGuid=$group.GroupGuid; GroupName=$group.Name})
            }
        }
        $identity=($server.ToLowerInvariant()+'|'+$prefix+'|'+(@($batch.Group.RegionalDN | Sort-Object -Unique) -join '|')+'|'+
            (@($options | ForEach-Object { $_.RegionalDN+'|'+$_.GroupGuid }) -join '|')).ToLowerInvariant()
        $history=@($Decisions | Where-Object { $_.Server -ieq $server -and $_.Prefix -ieq $prefix })
        if ($history.Count) { $identity+='|'+$history[-1].Id }
        $sha=[Security.Cryptography.SHA256]::Create()
        try { $id=([BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($identity)))).Replace('-','').ToLowerInvariant() }
        finally { $sha.Dispose() }
        [pscustomobject]@{Id=$id; Server=$server; Prefix=$prefix; Options=@($options.ToArray());
            RegionalCandidates=@($batch.Group.RegionalDN | Sort-Object -Unique); Reasons=@($batch.Group.Status | Sort-Object -Unique)}
    }
}

function Get-RegionalResolutionNotice {
    param($Request, [string[]]$Admins, [string]$StatePath, [bool]$Preview)
    $items=@("Pendencia: $($Request.Id)","Dominio/DC: $($Request.Server); Sigla: $($Request.Prefix)",
        "Baseline: $(Join-Path $StatePath 'baseline-regionais.json')",'Regionais encontradas:')
    $items+=@($Request.RegionalCandidates)
    $items+=@($Request.Options | ForEach-Object { "Opcao $($_.OptionId): $($_.GroupName) | $($_.RegionalDN) | GUID $($_.GroupGuid)" })
    $items+=@('Escolha por Resolve-RegionalBaseline.ps1 -StatePath <estado> -RequestId <pendencia> -OptionId <numero> -Reason <motivo>.',
        'Outro destino: substitua -OptionId por -GroupGuid <GUID> -RegionalDN <DN da regional>. O grupo sera validado no AD.',
        'A decisao afeta o encaminhamento desta sigla no dominio; nao move computadores nem autoriza exclusoes.')
    @{Id="regional-resolution/$($Request.Id)"; At=[datetime]::UtcNow.ToString('o'); Kind='RegionalResolution/'+$Request.Prefix;
        To=@($Admins); Cc=@(); Items=$items; Preview=$Preview}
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

function Get-RegionalMapping {
    param($Computer, $Groups, [string]$Server, [string]$ReviewContainerDN)
    $prefix = if ($Computer.Name.Length -ge 3) { $Computer.Name.Substring(0,3).ToUpperInvariant() } else { '' }
    $inReview = $ReviewContainerDN -and (Get-DnParent $Computer.DistinguishedName).Equals($ReviewContainerDN,[StringComparison]::OrdinalIgnoreCase)
    $Groups | Where-Object {
        $_.Prefix -eq $prefix -and $_.Server -eq $Server -and
        $_.Status -eq 'Ready' -and
        ($inReview -or $Computer.DistinguishedName.EndsWith(',' + $_.RegionalDN, [StringComparison]::OrdinalIgnoreCase))
    }
}

function Get-RegionalRecipients {
    param($Computer, $Groups, [string]$Server, [hashtable]$UserIndex, [string]$ReviewContainerDN)
    $mapping = @(Get-RegionalMapping $Computer $Groups $Server $ReviewContainerDN)
    if ($mapping.Count -ne 1) { return @() }
    $guids=@($mapping[0].GroupGuid)
    if ($mapping[0].PSObject.Properties['SupportGroupGuids']) { $guids=@($mapping[0].SupportGroupGuids) }
    $reference=$null; $result=@()
    foreach ($groupGuid in $guids) {
        $emails=@(Get-SupportGroupEmails $groupGuid $Server $UserIndex)
        if ($emails.Count -eq 0) { return @() }
        $signature=$emails -join "`n"
        if ($null -eq $reference) { $reference=$signature; $result=$emails }
        elseif ($reference -cne $signature) { return @() }
    }
    return $result
}

function Get-SupportGroupEmails {
    param($GroupGuid, [string]$Server, [hashtable]$UserIndex)
    Get-ADGroupMember -Identity $GroupGuid -Recursive -Server $Server -ErrorAction Stop |
        Where-Object objectClass -eq 'user' | ForEach-Object {
            if (Test-IgnoredContainer $_.DistinguishedName) { return }
            if ($null -ne $UserIndex -and $UserIndex.ContainsKey($_.DistinguishedName)) { $user = $UserIndex[$_.DistinguishedName] }
            else {
                $user = Get-ADUser -Identity $_.DistinguishedName -Properties mail -Server $Server -ErrorAction Stop
                if ($null -ne $UserIndex) { $UserIndex[$_.DistinguishedName]=$user }
            }
            if ($user.Enabled -and $user.mail) { ([string]$user.mail).Trim().ToLowerInvariant() }
        } | Where-Object { $_ } | Sort-Object -Unique
}

Export-ModuleMember -Function *
