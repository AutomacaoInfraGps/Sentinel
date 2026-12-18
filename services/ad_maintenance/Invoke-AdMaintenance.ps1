#Requires -Version 5.1
[CmdletBinding(SupportsShouldProcess, ConfirmImpact='High')]
param(
    [Parameter(Mandatory)][string]$ConfigPath,
    [Parameter(Mandatory)][string]$StatePath,
    [ValidateSet('Daily','Computers','ComputerInactivity')][string]$Routine = 'Daily',
    [switch]$Apply
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'AdMaintenance.psm1') -Force
$config = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
$previewOnly = (-not $Apply -or $WhatIfPreference)
if (@($config.Domains).Count -eq 0 -or $config.MaxChanges -lt 1 -or $config.MaxChangePercent -le 0 -or
    $config.MaxChangePercent -gt 100) { throw 'Configuracao invalida.' }
if ($config.HostnamePattern -and (-not $config.HostnamePattern.StartsWith('^') -or -not $config.HostnamePattern.EndsWith('$'))) {
    throw 'HostnamePattern deve ser uma expressao completa (^...$).'
}
if ($config.HostnamePattern) { $null = [regex]::new($config.HostnamePattern) }
if (-not (Test-Path -LiteralPath $StatePath -PathType Container)) { throw 'Prepare um diretorio privado para StatePath antes da execucao.' }
$state = (Resolve-Path -LiteralPath $StatePath).Path
$lock = [IO.File]::Open((Join-Path $state 'execution.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
try {
    Import-Module ActiveDirectory -ErrorAction Stop
    $now = Get-Date
    $run = [guid]::NewGuid().ToString()
    $ledger = Join-Path $state 'actions.jsonl'
    $outbox = Join-Path $state 'outbox.jsonl'
    $history = @()
    if (Test-Path -LiteralPath $ledger) {
        $history = @(Get-Content -LiteralPath $ledger -Encoding UTF8 | ForEach-Object { $_ | ConvertFrom-Json })
    }
    $unresolved = @($history | Group-Object OperationId | Where-Object { @($_.Group | Where-Object Status -ne 'Intent').Count -eq 0 } |
        ForEach-Object { $_.Group[0].Guid })
    $candidates = New-Object 'Collections.Generic.List[object]'
    $inventory = New-Object 'Collections.Generic.List[object]'
    $regionalGroups = @()
    $groupCatalog = @()
    $reviewContainers = @{}
    $changePopulation=0
    # Complete collection before any write: a failed domain aborts the whole run.
    foreach ($domain in $config.Domains) {
        $root = Get-ADRootDSE -Server $domain.Server -ErrorAction Stop
        if ($Routine -eq 'Computers') {
            $structure=Get-RegionalStructure $domain.Server $root.defaultNamingContext
            $reviewContainers[$domain.Server] = $structure.ReviewContainerDN
        }
        $common = @{Server=$domain.Server; SearchBase=$root.defaultNamingContext; SearchScope='Subtree'; Filter='*'; ErrorAction='Stop'}
        if ($Routine -eq 'Daily') {
            $objects = @(Get-ADUser @common -Properties lastLogonTimestamp,info,pager,adminCount,ProtectedFromAccidentalDeletion,userAccountControl)
        } elseif ($Routine -eq 'Computers') {
            $domainCount=0
            $evidence=$null
            $objects = @(Get-UnifiedComputers $domain.Server $root.defaultNamingContext -TotalCount ([ref]$domainCount) -BaselineEvidence ([ref]$evidence) -ReviewContainerDN $structure.ReviewContainerDN)
            $diagnostics=$null
            $regionalGroups += @(Get-RegionalGroups $domain.Server $root.defaultNamingContext $evidence.ToArray() -Structure $structure -GroupDiagnostics ([ref]$diagnostics))
            $groupCatalog += @($diagnostics.ToArray())
            $changePopulation += $domainCount
        } else {
            $objects = @(Get-UnifiedComputers $domain.Server $root.defaultNamingContext -IncludeAll)
        }
        if ($Routine -ne 'Computers') { $changePopulation += $objects.Count }
        foreach ($object in $objects) {
            if (Test-IgnoredContainer $object.DistinguishedName) { continue }
            $inventory.Add([pscustomobject]@{ Object=$object; Server=$domain.Server })
            if (Test-ProtectedObject $object $config) { continue }
            if ([string]$object.ObjectGUID -in $unresolved) { throw 'Operacao anterior sem resultado: reconciliar actions.jsonl antes de continuar.' }
            $action = $null
            if ($Routine -eq 'Daily') {
                $days = Get-InactivityDays $object.lastLogonTimestamp $now
                if ($object.Enabled -and $null -ne $days -and $days -ge 90) { $action = 'DisableUser' }
            } elseif ($Routine -eq 'Computers') {
                if ((Get-UnifiedComputerDisposition $object $config $reviewContainers[$domain.Server] $now) -eq 'DeleteMicrosoftHostname') { $action='DeleteMicrosoftHostname' }
            } else { $action = Get-ComputerDecision $object $config $now }
            if ($action) { $candidates.Add([pscustomobject]@{Object=$object; Server=$domain.Server; Action=$action}) }
        }
    }
    if ($Routine -eq 'Computers') {
        $decisions=@(Read-RegionalDecisions $state)
        $regionalGroups=@(Resolve-SharedRegionalSupport $regionalGroups -Catalog $groupCatalog)
        $regionalGroups=@(Merge-RegionalDecisions $regionalGroups $groupCatalog $decisions)
        $requests=@(Get-RegionalResolutionRequests $regionalGroups $groupCatalog $decisions)
        Write-RegionalBaseline (Join-Path $state 'baseline-regionais.json') $regionalGroups -Requests $requests -Catalog $groupCatalog
        $admins=@()
        if ($config.PSObject.Properties['BaselineAdminEmails']) { $admins=@($config.BaselineAdminEmails) }
        foreach ($request in $requests) {
            Write-MaintenanceEvent $outbox (Get-RegionalResolutionNotice $request $admins $state $previewOnly)
        }
    }
    if ($Apply -and ($candidates.Count -gt $config.MaxChanges -or
        ($changePopulation -gt 0 -and 100 * $candidates.Count / $changePopulation -gt $config.MaxChangePercent))) {
        throw 'Limite de alteracoes excedido. Revise a simulacao e os limites antes de aplicar.'
    }
    $deletedGuids = @{}
    foreach ($candidate in $candidates) {
        $object = $candidate.Object
        $event = [ordered]@{ RunId=$run; OperationId=([guid]::NewGuid().ToString()); At=$now.ToString('o');
            Guid=[string]$object.ObjectGUID; Name=$object.Name; DN=$object.DistinguishedName;
            Server=$candidate.Server; Action=$candidate.Action; Status='Preview'; LastLogonTimestamp=$object.lastLogonTimestamp }
        if ($candidate.Action -eq 'DeleteMicrosoftHostname') { $event['CreatedAt']=$object.whenCreated.ToUniversalTime().ToString('o') }
        if (-not $Apply -or -not $PSCmdlet.ShouldProcess($object.DistinguishedName, $candidate.Action)) {
            Write-MaintenanceEvent $ledger $event
            continue
        }
        # Re-read by immutable identity on the same DC immediately before mutation.
        if ($candidate.Action -eq 'DisableUser') {
            $fresh = Get-ADUser -Identity $object.ObjectGUID -Server $candidate.Server -Properties lastLogonTimestamp,info,adminCount,ProtectedFromAccidentalDeletion,userAccountControl
            if (-not $fresh.Enabled -or (Test-ProtectedObject $fresh $config)) { continue }
            $days = Get-InactivityDays $fresh.lastLogonTimestamp (Get-Date)
            if ($null -eq $days -or $days -lt 90) { continue }
        } else {
            $fresh = Get-ADComputer -Identity $object.ObjectGUID -Server $candidate.Server -Properties lastLogonTimestamp,whenCreated,adminCount,ProtectedFromAccidentalDeletion,userAccountControl
            if (Test-ProtectedObject $fresh $config) { continue }
            if ($candidate.Action -eq 'DeleteMicrosoftHostname') {
                if ((Get-UnifiedComputerDisposition $fresh $config $reviewContainers[$candidate.Server] (Get-Date)) -ne 'DeleteMicrosoftHostname') { continue }
            } elseif ((Get-ComputerDecision $fresh $config (Get-Date)) -ne $candidate.Action) { continue }
        }
        $event.Status = 'Intent'; $event.At = (Get-Date).ToString('o')
        Write-MaintenanceEvent $ledger $event
        try {
            if ($candidate.Action -eq 'DisableUser') {
                $last = [datetime]::FromFileTimeUtc([long]$fresh.lastLogonTimestamp).ToLocalTime().ToString('dd/MM/yyyy HH:mm')
                $accent = [char]0x00E1
                $note = "Usuario desativado devido a inatividade h$accent $days dias. (Ultimo Logon $last)"
                # One LDAP modify updates Notes and the disabled bit together, preserving other UAC flags.
                $notes = (@([string]$fresh.info, $note) | Where-Object { $_ }) -join "`r`n"
                Set-ADUser -Identity $fresh.ObjectGUID -Server $candidate.Server -Replace @{info=$notes; userAccountControl=([int]$fresh.userAccountControl -bor 2)} -ErrorAction Stop
            } else {
                Remove-ADComputer -Identity $fresh.ObjectGUID -Server $candidate.Server -Confirm:$false -ErrorAction Stop
                $deletedGuids[[string]$fresh.ObjectGUID]=$true
            }
            $event.Status = 'Succeeded'
        } catch {
            # Keep an unresolved intent on uncertain write outcomes; do not blindly retry a destructive action.
            throw 'Falha na alteracao AD; resultado incerto registrado no diario. Reconciliacao obrigatoria.'
        }
        $event.At = (Get-Date).ToString('o')
        Write-MaintenanceEvent $ledger $event
    }
    $alerts = @{}
    $alertComputers = @{}
    foreach ($entry in $inventory) {
        $object = $entry.Object
        if ($Routine -eq 'Daily') {
            if ($object.Enabled -and -not (Test-PagerValid $object.pager)) {
                if (-not $alerts.ContainsKey('pager')) { $alerts['pager'] = @() }
                $alerts['pager'] += $object.SamAccountName
            }
        } elseif ($Routine -eq 'Computers') {
            if ($deletedGuids.ContainsKey([string]$object.ObjectGUID)) { continue }
            $disposition = Get-UnifiedComputerDisposition $object $config $reviewContainers[$entry.Server] $now
            if ($disposition -in @('UnknownHostname','CreationUnknown') -or
                ($disposition -eq 'DeleteMicrosoftHostname' -and (Test-ProtectedObject $object $config))) {
                $alertKind = if ($disposition -eq 'DeleteMicrosoftHostname') { 'ProtectedMicrosoftHostname' } else { $disposition }
                $nameKey = "$alertKind/$($entry.Server)"
                if (-not $alerts.ContainsKey($nameKey)) { $alerts[$nameKey] = @() }
                $alerts[$nameKey] += $object.Name
            }
            if ($disposition -ne 'RegionalPending') { continue }
            $prefix = if ($object.Name.Length -ge 3) { $object.Name.Substring(0,3).ToUpperInvariant() } else { '???' }
            $key = "RegionalPending/$prefix/$($entry.Server)"
            if (-not $alerts.ContainsKey($key)) { $alerts[$key] = @() }
            $alerts[$key] += $object.Name
            $alertComputers[$key]=$object
        }
    }
    foreach ($key in $alerts.Keys) {
        $regional = @()
        if ($key.StartsWith('RegionalPending/')) {
            $parts = $key.Split('/')
            try { $regional = @(Get-RegionalRecipients $alertComputers[$key] $regionalGroups $parts[2] -ReviewContainerDN $reviewContainers[$parts[2]]) }
            catch { $regional = @() }
        }
        $notice = @{Id="$($now.ToString('yyyy-MM-dd'))/$Routine/$key"; At=$now.ToString('o'); Kind=$key;
            To=@($config.InfraEmails); Cc=@(); Items=@($alerts[$key]); RunId=$run; Preview=$previewOnly}
        if ($regional.Count -gt 0) { $notice.To=$regional; $notice.Cc=@($config.InfraEmails) }
        Write-MaintenanceEvent $outbox $notice
    }
    [pscustomobject]@{RunId=$run; Routine=$Routine; Objects=$inventory.Count; Population=$changePopulation; Candidates=$candidates.Count; Apply=[bool]$Apply}
} finally { $lock.Dispose() }
