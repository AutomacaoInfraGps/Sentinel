$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$root = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$worker = Join-Path $root 'scripts/Test-SiriusGmsaWorker.ps1'
$tokens = $null; $errorsFound = $null
$tree = [Management.Automation.Language.Parser]::ParseFile($worker, [ref]$tokens, [ref]$errorsFound)
if ($errorsFound.Count) { throw 'Worker parse failure.' }
$helper = $tree.Find({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Measure-Probe' }, $true)
. ([scriptblock]::Create($helper.Extent.Text))
$probes = @($tree.FindAll({ param($n)
    $n -is [Management.Automation.Language.CommandAst] -and $n.GetCommandName() -eq 'Measure-Probe'
}, $true) | Where-Object { $_.CommandElements[1].Value -ne 'dns' })
$wmi = @{ ComputerName = 'sirius.galaxia.local'; Namespace = 'root\cimv2'
    Authority = 'Kerberos:GALAXIA\SIRIUS'; Authentication = 'PacketPrivacy'; Impersonation = 'Impersonate' }
$script:failClass = ''
$script:classes = @()
function Get-WmiObject {
    [CmdletBinding()]
    param($Class, $ComputerName, $Namespace, $Authority, $Authentication, $Impersonation, $Filter)
    if ($ComputerName -ne 'sirius.galaxia.local' -or $Authority -ne 'Kerberos:GALAXIA\SIRIUS' -or
        $Namespace -ne 'root\cimv2' -or $Authentication -ne 'PacketPrivacy') { throw 'Wrong transport.' }
    $script:classes += $Class
    if ($Class -eq $script:failClass) { throw 'PRIVATE_SYNTHETIC_ERROR' }
    switch ($Class) {
        'Win32_OperatingSystem' {
            $os = [pscustomobject]@{ Caption = 'Synthetic Windows'; Version = 'test'; LastBootUpTime = 'synthetic' }
            $os | Add-Member ScriptMethod ConvertToDateTime { param($v) (Get-Date).AddHours(-12) }
            $os
        }
        'Win32_ComputerSystem' { [pscustomobject]@{ Name = 'SIRIUS'; TotalPhysicalMemory = 8GB
            Manufacturer = 'Synthetic'; Model = 'Synthetic'; NumberOfProcessors = 2 } }
        'Win32_Processor' { [pscustomobject]@{ Name = 'Synthetic CPU'; LoadPercentage = 0 } }
        'Win32_LogicalDisk' {
            if ($Filter -ne 'DriveType=3') { throw 'Wrong disk filter.' }
            [pscustomobject]@{ DeviceID = 'C:'; Size = 100GB; FreeSpace = 50GB }
        }
        'Win32_Service' {
            [pscustomobject]@{ Name = 'BitdefenderSynthetic'; DisplayName = 'Synthetic'; State = 'Running'; StartMode = 'Auto' }
            [pscustomobject]@{ Name = 'Other'; DisplayName = 'Other'; State = 'Stopped'; StartMode = 'Manual' }
        }
        default { throw 'Unexpected class.' }
    }
}
$report = @{ consultas = [ordered]@{} }
foreach ($probe in $probes) {
    $body = [scriptblock]::Create($probe.CommandElements[-1].ScriptBlock.EndBlock.Extent.Text)
    Measure-Probe $probe.CommandElements[1].Value $body
}
if ($report.consultas.Count -ne 5 -or @($report.consultas.Values | Where-Object { -not $_.confirmado }).Count) {
    throw ('Synthetic successful queries failed: ' + ($report | ConvertTo-Json -Depth 8))
}
if ($report.consultas.servicos.dados.quantidade -ne 2 -or $report.consultas.memoria_e_modelo.dados.memoria_gib -ne 8) {
    throw 'Wrong hardware/service payload.'
}
$script:failClass = 'Win32_Service'
$serviceProbe = @($probes | Where-Object { $_.CommandElements[1].Value -eq 'servicos' })[0]
Measure-Probe 'servicos' ([scriptblock]::Create($serviceProbe.CommandElements[-1].ScriptBlock.EndBlock.Extent.Text))
if ($report.consultas.servicos.confirmado -or ($report | ConvertTo-Json -Depth 8) -match 'PRIVATE_SYNTHETIC_ERROR') {
    throw 'Service failure must be explicit and sanitized.'
}
Measure-Probe 'management_error' { throw [System.Management.ManagementException]::new('PRIVATE_WMI_ERROR') }
if (-not $report.consultas.management_error.Contains('wmi_codigo') -or
    -not $report.consultas.management_error.Contains('wmi_codigo_hex') -or
    ($report | ConvertTo-Json -Depth 8) -match 'PRIVATE_WMI_ERROR') {
    throw 'Typed WBEM code must be available without private error text.'
}
@{ consultas_sinteticas_aprovadas = 5; falha_de_servicos_sanitizada = $true
   codigo_wmi_especifico_conferido = $true
   gmsa_real_executada = $false; rede_consultada = $false } | ConvertTo-Json
