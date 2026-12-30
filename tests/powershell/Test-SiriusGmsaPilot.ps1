$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$root = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$worker = Join-Path $root 'scripts/Test-SiriusGmsaWorker.ps1'
$tokens = $null; $errorsFound = $null
$tree = [Management.Automation.Language.Parser]::ParseFile($worker, [ref]$tokens, [ref]$errorsFound)
if ($errorsFound.Count) { throw 'Worker parse failure.' }
foreach ($functionName in @('Measure-Probe', 'New-ServiceDiagnostic')) {
    $helper = $tree.Find({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $functionName }, $true)
    . ([scriptblock]::Create($helper.Extent.Text))
}
function Get-ProbeBody($Command) {
    $block = @($Command.CommandElements | Where-Object { $_ -is [Management.Automation.Language.ScriptBlockExpressionAst] })[0]
    [scriptblock]::Create($block.ScriptBlock.EndBlock.Extent.Text)
}
$probes = @($tree.FindAll({ param($n)
    $n -is [Management.Automation.Language.CommandAst] -and $n.GetCommandName() -eq 'Measure-Probe'
}, $true) | Where-Object { $_.CommandElements[1].Value -ne 'dns' })
$wmi = @{ ComputerName = 'sirius.galaxia.local'; Namespace = 'root\cimv2'
    Authority = 'Kerberos:GALAXIA\SIRIUS'; Authentication = 'PacketPrivacy'; Impersonation = 'Impersonate' }
$script:failClass = ''
$script:classes = @()
$script:serviceScenario = 'success'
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
            switch ($script:serviceScenario) {
                'query_error' { throw [System.Management.ManagementException]::new('PRIVATE_SYNTHETIC_ERROR') }
                'empty' { return }
                'incomplete' {
                    [pscustomobject]@{ Name = ''; DisplayName = ''; State = $null; StartMode = '' }
                    return
                }
                'field_error' { [pscustomobject]@{ Name = 'Other'; StartMode = 'Manual' }; return }
                'count_error' {
                    [pscustomobject]@{ Name = 'Other'; State = 'Running'; StartMode = 'Auto' }
                    return
                }
                'no_bitdefender' {
                    [pscustomobject]@{ Name = 'Other'; DisplayName = 'Other'; State = 'Running'; StartMode = 'Auto' }
                    return
                }
                'inventory_77' {
                    foreach ($number in 1..76) {
                        $name = if ($number -eq 1) { 'BITS' } elseif ($number -eq 2) { 'Netlogon' } else { 'Synthetic' + $number }
                        [pscustomobject]@{ Name = $name; DisplayName = 'Synthetic'; State = 'Running'; StartMode = 'Auto' }
                    }
                    [pscustomobject]@{ Name = 'Incomplete77'; DisplayName = 'Synthetic'; State = ''; StartMode = 'Manual' }
                    return
                }
                'detail_limit' {
                    foreach ($number in 1..12) {
                        [pscustomobject]@{ Name = ('Incomplete' + $number); DisplayName = 'PRIVATE_DISPLAY';
                            State = ''; StartMode = 'Auto'; StartName = 'PRIVATE_ACCOUNT'; PathName = 'PRIVATE_COMMAND' }
                    }
                    return
                }
                'visible_without_bitdefender' {
                    [pscustomobject]@{ Name = 'BITS'; DisplayName = 'Synthetic'; State = 'Stopped'; StartMode = 'Manual' }
                    [pscustomobject]@{ Name = 'Netlogon'; DisplayName = 'Synthetic'; State = 'Running'; StartMode = 'Auto' }
                    return
                }
            }
            [pscustomobject]@{ Name = 'BitdefenderSynthetic'; DisplayName = 'Synthetic'; State = 'Running'; StartMode = 'Auto' }
            [pscustomobject]@{ Name = 'Other'; DisplayName = 'Other'; State = 'Stopped'; StartMode = 'Manual' }
        }
        default { throw 'Unexpected class.' }
    }
}
$report = @{ consultas = [ordered]@{} }
foreach ($probe in $probes) {
    $body = Get-ProbeBody $probe
    if ($probe.CommandElements[1].Value -eq 'servicos') {
        $svcDiag = New-ServiceDiagnostic
        Measure-Probe 'servicos' $body -Diagnostic $svcDiag
    } else {
        Measure-Probe $probe.CommandElements[1].Value $body
    }
}
if ($report.consultas.Count -ne 5 -or @($report.consultas.Values | Where-Object { -not $_.confirmado }).Count) {
    throw ('Synthetic successful queries failed: ' + ($report | ConvertTo-Json -Depth 8))
}
if ($report.consultas.servicos.dados.quantidade -ne 2 -or $report.consultas.memoria_e_modelo.dados.memoria_gib -ne 8) {
    throw 'Wrong hardware/service payload.'
}
$serviceProbe = @($probes | Where-Object { $_.CommandElements[1].Value -eq 'servicos' })[0]
$cases = @(
    @{ scenario = 'success'; confirmed = $true; reason = 'ok'; queryCompleted = $true; count = 2 },
    @{ scenario = 'query_error'; confirmed = $false; reason = 'erro_consulta'; queryCompleted = $false; count = $null },
    @{ scenario = 'empty'; confirmed = $false; reason = 'lista_vazia'; queryCompleted = $true; count = 0 },
    @{ scenario = 'incomplete'; confirmed = $false; reason = 'campos_incompletos'; queryCompleted = $true; count = 1 },
    @{ scenario = 'field_error'; confirmed = $false; reason = 'erro_leitura_campos'; queryCompleted = $true; count = 1 },
    @{ scenario = 'count_error'; confirmed = $false; reason = 'erro_contagem'; queryCompleted = $true; count = 1 },
    @{ scenario = 'no_bitdefender'; confirmed = $true; reason = 'ok'; queryCompleted = $true; count = 1 },
    @{ scenario = 'inventory_77'; confirmed = $false; reason = 'campos_incompletos'; queryCompleted = $true; count = 77 },
    @{ scenario = 'detail_limit'; confirmed = $false; reason = 'campos_incompletos'; queryCompleted = $true; count = 12 },
    @{ scenario = 'visible_without_bitdefender'; confirmed = $true; reason = 'ok'; queryCompleted = $true; count = 2 }
)
foreach ($case in $cases) {
    $script:serviceScenario = $case.scenario
    $before = $script:classes.Count
    $svcDiag = New-ServiceDiagnostic
    Measure-Probe 'servicos' (Get-ProbeBody $serviceProbe) -Diagnostic $svcDiag
    $result = $report.consultas.servicos
    $diag = $result.diagnostico
    if ($result.confirmado -ne $case.confirmed -or $diag.motivo -ne $case.reason -or
        $diag.consulta_concluida -ne $case.queryCompleted -or $diag.quantidade -ne $case.count -or
        $script:classes.Count -ne ($before + 1)) { throw ('Wrong service diagnostic: ' + $case.scenario) }
    if ($case.scenario -eq 'incomplete' -and
        ($diag.sem_nome -ne 1 -or $diag.sem_estado -ne 1 -or $diag.sem_modo_inicio -ne 1 -or $diag.linhas_incompletas -ne 1)) {
        throw 'Missing fields must be counted without duplicating rows.'
    }
    if ($case.scenario -eq 'query_error' -and -not $result.Contains('wmi_codigo')) { throw 'WBEM status lost.' }
    if ($case.scenario -eq 'no_bitdefender' -and $result.dados.bitdefender_servicos -ne 0) { throw 'Bitdefender is not mandatory.' }
    if ($diag.inventario_integral_validado) { throw 'Enumeration alone cannot prove full inventory.' }
    if ($case.scenario -eq 'inventory_77' -and
        ($diag.linhas_completas -ne 76 -or $diag.linhas_incompletas -ne 1 -or
         @($diag.incompletos).Count -ne 1 -or $diag.incompletos[0].nome -ne 'Incomplete77' -or
         @($diag.incompletos[0].faltam).Count -ne 1 -or $diag.incompletos[0].faltam[0] -ne 'State' -or
         -not $diag.bits_visivel -or -not $diag.netlogon_visivel)) { throw '77-service diagnostic mismatch.' }
    if ($case.scenario -eq 'detail_limit' -and
        (@($diag.incompletos).Count -ne 10 -or $diag.detalhes_omitidos -ne 2 -or $diag.linhas_completas -ne 0)) {
        throw 'Incomplete service details must be bounded.'
    }
    if ($case.scenario -eq 'no_bitdefender' -and ($diag.bits_visivel -or $diag.netlogon_visivel)) {
        throw 'Visibility must reflect returned services.'
    }
    if ($case.scenario -eq 'visible_without_bitdefender' -and
        (-not $diag.bits_visivel -or -not $diag.netlogon_visivel -or $result.dados.bitdefender_servicos -ne 0)) {
        throw 'Visibility must not require Running state or Bitdefender.'
    }
    if (($result | ConvertTo-Json -Depth 8) -match 'PRIVATE_SYNTHETIC_ERROR|BitdefenderSynthetic|PRIVATE_DISPLAY|PRIVATE_ACCOUNT|PRIVATE_COMMAND') {
        throw 'Service details or private error text leaked.'
    }
}
Measure-Probe 'management_error' { throw [System.Management.ManagementException]::new('PRIVATE_WMI_ERROR') }
if (-not $report.consultas.management_error.Contains('wmi_codigo') -or
    -not $report.consultas.management_error.Contains('wmi_codigo_hex') -or
    ($report | ConvertTo-Json -Depth 8) -match 'PRIVATE_WMI_ERROR') {
    throw 'Typed WBEM code must be available without private error text.'
}
@{ consultas_sinteticas_aprovadas = 5; falha_de_servicos_sanitizada = $true
   cenarios_servicos_aprovados = $cases.Count
   codigo_wmi_especifico_conferido = $true
   gmsa_real_executada = $false; rede_consultada = $false } | ConvertTo-Json
