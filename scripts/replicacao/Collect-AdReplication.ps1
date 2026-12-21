[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidateSet('Inventory', 'Replication', 'Probe', 'Infrastructure', 'Shares', 'Summary', 'DCDiag', 'Time')]
    [string]$Action,
    [Parameter(Mandatory)]
    [string]$Target,
    [Parameter(Mandatory)]
    [string]$StartGate,
    [string]$ProbeBase64,
    [string]$HomeServer,
    [switch]$IsGlobalCatalog,
    [switch]$IsRidMaster
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$WarningPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

function Invoke-Observation {
    param([scriptblock]$Query)
    try {
        @{ state = 'collected'; value = (& $Query) }
    }
    catch {
        $reason = if ($_.CategoryInfo.Category -eq 'PermissionDenied' -or
            $_.CategoryInfo.Category -eq 'SecurityError' -or
            $_.Exception -is [System.UnauthorizedAccessException]) { 'access_denied' } else { 'query_failed' }
        @{ state = 'inconclusive'; reason = $reason }
    }
}

function Format-AdDate {
    param($Value)
    if ($Value -is [datetime] -and $Value.Year -gt 1601) {
        $Value.ToUniversalTime().ToString('o')
    }
}

function Test-ControllerPorts {
    param([string]$Computer, [System.Collections.IDictionary]$Ports)
    $connections = @()
    try {
        foreach ($port in $Ports.GetEnumerator()) {
            $client = [System.Net.Sockets.TcpClient]::new()
            $connections += @{ Name = $port.Key; Client = $client; Task = $client.ConnectAsync($Computer, $port.Value) }
        }
        try { [void][System.Threading.Tasks.Task]::WaitAll([System.Threading.Tasks.Task[]]@($connections.Task), 2000) }
        catch { # Refused connections are individual failed probes.
        }
        $checks = [ordered]@{}
        foreach ($connection in $connections) {
            $checks[$connection.Name] = @{ state = 'collected'; value = $connection.Client.Connected }
        }
        $checks
    }
    finally {
        foreach ($connection in $connections) { $connection.Client.Dispose() }
    }
}

function Invoke-RemoteDiagnostic {
    param([string]$Name, [string[]]$Arguments, [string[]]$Tests)
    $tool = Get-Command $Name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -eq $tool) {
        return @{ state = 'inconclusive'; reason = 'tool_missing' }
    }

    # Native tools can write valid diagnostics to stderr.
    $ErrorActionPreference = 'Continue'
    $output = (& $tool.Source @Arguments 2>&1 | ForEach-Object { [string]$_ }) -join "`n"
    $exitCode = $LASTEXITCODE
    $limit = 120000
    $value = @{
        exit_code = $exitCode
        output = $output.Substring(0, [Math]::Min($output.Length, $limit))
        truncated = $output.Length -gt $limit
    }
    if ($Tests) {
        $value.tests = $Tests
        $value.passed_tests = @($Tests | Where-Object { $output -match "(?im)passed test\s+$([regex]::Escape($_))\s*$" })
        $value.failed_tests = @($Tests | Where-Object { $output -match "(?im)failed test\s+$([regex]::Escape($_))\s*$" })
        $value.test_results = @(
            foreach ($test in $Tests) {
                $section = [regex]::Match($output, "(?is)Starting test:\s*$([regex]::Escape($test))\b.*?(?=Starting test:|\z)").Value
                $denied = $section -match '(?i)access (?:is |was )?denied|does not have permission|must have network logon privileges'
                if ($test -in $value.failed_tests -and $denied) {
                    @{ name = $test; state = 'inconclusive'; reason = 'access_denied' }
                }
                elseif ($test -in $value.failed_tests) {
                    @{ name = $test; state = 'failed' }
                }
                elseif ($test -in $value.passed_tests) {
                    @{ name = $test; state = 'passed' }
                }
                else {
                    @{ name = $test; state = 'inconclusive'; reason = 'native_result_inconclusive' }
                }
            }
        )
        # Keep only evidence displayed by the diagnostic log, without discovery dumps.
        $sections = @(
            foreach ($test in $Tests) {
                $section = [regex]::Match($output, "(?is)Starting test:\s*$([regex]::Escape($test))\b.*?(?=Starting test:|\z)").Value
                if ($section) {
                    $verdict = [regex]::Match($section, "(?im)^.*(?:passed|failed) test\s+$([regex]::Escape($test))\s*$")
                    if ($verdict.Success) { $section = $section.Substring(0, $verdict.Index + $verdict.Length) }
                    ($section -split '\r?\n' | Where-Object { $_ -notmatch 'Test omitted by user request:' }) -join "`n"
                }
            }
        )
        if ($sections.Count) {
            $evidence = $sections -join "`n`n"
            $value.output = $evidence.Substring(0, [Math]::Min($evidence.Length, $limit))
            $value.truncated = $evidence.Length -gt $limit
        }
    }
    @{ state = 'collected'; value = $value }
}

$gateDeadline = [DateTime]::UtcNow.AddSeconds(15)
while (-not (Test-Path -LiteralPath $StartGate -PathType Leaf)) {
    if ([DateTime]::UtcNow -ge $gateDeadline) { exit 72 }
    Start-Sleep -Milliseconds 50
}

try {
    if ($Action -in @('Inventory', 'Replication')) {
        $module = Get-Module -ListAvailable -Name ActiveDirectory
        if (-not $module) {
            [Console]::WriteLine('{"state":"inconclusive","reason":"module_missing"}')
            exit 0
        }
        Import-Module ActiveDirectory
    }

    $result = switch ($Action) {
        'Inventory' {
            @{
                controllers = Invoke-Observation {
                    ,@(Get-ADDomainController -Filter * -Server $Target | ForEach-Object {
                        @{
                            host = $_.HostName
                            site = $_.Site
                            ipv4 = $_.IPv4Address
                            operating_system = $_.OperatingSystem
                            global_catalog = $_.IsGlobalCatalog
                            read_only = $_.IsReadOnly
                            ntds_dn = $_.NTDSSettingsObjectDN
                        }
                    })
                }
                roles = Invoke-Observation {
                    $domain = Get-ADDomain -Identity $Target -Server $Target
                    [ordered]@{
                        'PDC Emulator' = $domain.PDCEmulator
                        'RID Master' = $domain.RIDMaster
                        'Infrastructure Master' = $domain.InfrastructureMaster
                    }
                }
            }
        }
        'Replication' {
            @{
                failures = Invoke-Observation {
                    ,@(Get-ADReplicationFailure -Target $Target -Scope Server | Where-Object { $_.FailureCount -gt 0 } |
                        ForEach-Object {
                            @{
                                source = [string]$_.Partner
                                first_failure = Format-AdDate $_.FirstFailureTime
                                count = $_.FailureCount
                                error_code = $_.LastError
                            }
                        })
                }
                queue = Invoke-Observation {
                    @(Get-ADReplicationQueueOperation -Server $Target).Count
                }
            }
        }
        'Probe' {
            # Probe DNS, ICMP and several services before attempting ADWS or UNC access.
            $checks = [ordered]@{
                'DNS' = Invoke-Observation {
                    ,@([System.Net.Dns]::GetHostAddresses($Target) | ForEach-Object { $_.IPAddressToString })
                }
            }
            $availability = @{ state = 'collected'; value = $true }
            $probePorts = [ordered]@{
                'DNS TCP 53' = 53
                'Kerberos TCP 88' = 88
                'RPC TCP 135' = 135
                'LDAP TCP 389' = 389
                'SMB TCP 445' = 445
                'LDAPS TCP 636' = 636
                'ADWS TCP 9389' = 9389
            }
            if ($IsGlobalCatalog) { $probePorts['Global Catalog TCP 3268'] = 3268 }
            if ($checks['DNS'].state -ne 'collected' -or -not $checks['DNS'].value) {
                $availability = @{ state = 'inconclusive'; reason = 'dns_unresolved' }
                $checks['Ping'] = $availability
                foreach ($name in $probePorts.Keys) { $checks[$name] = $availability }
            }
            else {
                $checks['Ping'] = Invoke-Observation {
                    $ping = [System.Net.NetworkInformation.Ping]::new()
                    try { $ping.Send($Target, 2000).Status -eq 'Success' }
                    finally { $ping.Dispose() }
                }
                $probes = Test-ControllerPorts $Target $probePorts
                foreach ($name in $probes.Keys) { $checks[$name] = $probes[$name] }
                $responded = $checks['Ping'].state -eq 'collected' -and $checks['Ping'].value -eq $true
                foreach ($probe in $probes.Values) { if ($probe.value) { $responded = $true } }
                if (-not $responded) { $availability = @{ state = 'inconclusive'; reason = 'controller_unreachable' } }
            }
            $checks
        }
        'Infrastructure' {
            $probe = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($ProbeBase64)) | ConvertFrom-Json
            $checks = [ordered]@{}
            foreach ($property in $probe.value.PSObject.Properties) { $checks[$property.Name] = $property.Value }
            $availability = $probe.availability
            if ($availability.state -ne 'collected') {
                foreach ($name in @('Consulta AD', 'SYSVOL', 'NETLOGON')) { $checks[$name] = $availability }
            }
            else {
                if (-not $checks['ADWS TCP 9389'].value) {
                    $checks['Consulta AD'] = @{ state = 'inconclusive'; reason = 'adws_unavailable' }
                }
                else { $checks['Consulta AD'] = Invoke-Observation {
                    Import-Module ActiveDirectory
                    $null = Get-ADDomainController -Identity $Target -Server $Target
                    $true
                } }
            }
            $checks
        }
        'Shares' {
            @{
                'SYSVOL' = Invoke-Observation { Test-Path -LiteralPath "\\$Target\SYSVOL" }
                'NETLOGON' = Invoke-Observation { Test-Path -LiteralPath "\\$Target\NETLOGON" }
            }
        }
        'Summary' {
            $domainDn = ($Target.Split('.') | ForEach-Object { "DC=$_" }) -join ','
            $arguments = @('/replsummary', "nc:$domainDn", '/bysrc', '/bydest')
            if ($HomeServer) { $arguments += "/homeserver:$HomeServer" }
            Invoke-RemoteDiagnostic 'repadmin.exe' $arguments
        }
        'DCDiag' {
            $tests = @('Advertising', 'KnowsOfRoleHolders')
            if ($IsRidMaster) { $tests += 'RidManager' }
            $arguments = @("/s:$Target", '/v') + @($tests | ForEach-Object { "/test:$_" })
            $tests = @('Connectivity') + $tests
            Invoke-RemoteDiagnostic 'dcdiag.exe' $arguments $tests
        }
        'Time' {
            @{
                offset = Invoke-RemoteDiagnostic 'w32tm.exe' @('/stripchart', "/computer:$Target", '/dataonly', '/samples:5')
            }
        }
    }
    $payload = if ($Action -in @('DCDiag', 'Summary')) { $result } else { @{ state = 'collected'; value = $result } }
    if ($Action -in @('Probe', 'Infrastructure')) { $payload.availability = $availability }
    [Console]::WriteLine((ConvertTo-Json -InputObject $payload -Depth 12 -Compress))
}
catch {
    [Console]::WriteLine('{"state":"inconclusive","reason":"query_failed"}')
}
