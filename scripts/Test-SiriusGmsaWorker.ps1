[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$OutputPath,
    [Parameter(Mandatory)][ValidatePattern('^[a-f0-9]{32}$')][string]$RunId,
    [Parameter(Mandatory)][ValidatePattern('^S-1-[0-9-]+$')][string]$ExpectedSid
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$report = [ordered]@{
    modo = 'piloto_sirius_gmsa_wmi_dcom'; execucao = $RunId
    versao_diagnostico = 'servicos-2'
    iniciado_em_utc = [DateTime]::UtcNow.ToString('o')
    alvo = 'sirius.galaxia.local'; ip_esperado = '10.254.12.11'
    conta_gmsa_confirmada = $false; kerberos_exigido = $true
    consultas = [ordered]@{}; piloto_confirmado = $false
    postgres_acessado = $false; dpapi_acessado = $false
    sentinel_alterado = $false; servicos_alterados = $false
    permissoes_de_escrita_nao_testadas = $true
}
function Measure-Probe([string]$Name, [scriptblock]$Probe, [System.Collections.IDictionary]$Diagnostic = $null) {
    $watch = [Diagnostics.Stopwatch]::StartNew()
    try {
        $data = & $Probe
        $report.consultas[$Name] = [ordered]@{ confirmado = $true; dados = $data }
    } catch {
        $report.consultas[$Name] = [ordered]@{
            confirmado = $false; tipo = $_.Exception.GetType().Name
            hresult = ('0x{0:X8}' -f $_.Exception.HResult)
        }
        # ManagementException.HResult identifies the wrapper, not the WBEM cause.
        # Export only the typed status, never driver messages or ErrorInformation.
        $exception = $_.Exception
        for ($depth = 0; $null -ne $exception -and $depth -lt 5; $depth++) {
            if ($exception -is [System.Management.ManagementException]) {
                $report.consultas[$Name]['wmi_codigo'] = [string]$exception.ErrorCode
                $report.consultas[$Name]['wmi_codigo_hex'] = ('0x{0:X8}' -f [int]$exception.ErrorCode)
                break
            }
            $exception = $exception.InnerException
        }
    }
    if ($null -ne $Diagnostic) {
        $report.consultas[$Name]['diagnostico'] = $Diagnostic
    }
    $report.consultas[$Name]['duracao_ms'] = $watch.ElapsedMilliseconds
}
function New-ServiceDiagnostic {
    [ordered]@{
        inicio_utc = [DateTime]::UtcNow.ToString('o')
        etapa = 'consulta_wmi'; motivo = 'erro_consulta'
        consulta_concluida = $false; quantidade = $null
        linhas_incompletas = $null; sem_nome = $null
        sem_estado = $null; sem_modo_inicio = $null
        linhas_completas = $null; incompletos = $null; detalhes_omitidos = $null
        bits_visivel = $null; netlogon_visivel = $null
        inventario_integral_validado = $false
    }
}
try {
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Host divergente.' }
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $report.conta_gmsa_confirmada = $identity.User.Value -eq $ExpectedSid -and
        $identity.Name -ieq 'GALAXIA\gmsaRigelMon$'
    if (-not $report.conta_gmsa_confirmada) { throw 'Identidade divergente.' }
    Measure-Probe 'dns' {
        $addresses = @([Net.Dns]::GetHostAddresses('sirius.galaxia.local') |
            ForEach-Object { $_.IPAddressToString })
        if ('10.254.12.11' -notin $addresses) { throw 'DNS divergente.' }
        @{ ip_esperado_confirmado = $true }
    }
    if (-not $report.consultas.dns.confirmado) { throw 'DNS nao confirmado.' }
    foreach ($destination in @('sirius.galaxia.local', '10.254.12.11')) {
        $ping = New-Object Net.NetworkInformation.Ping
        try {
            $reply = $ping.Send($destination, 2000)
            $report.consultas['ping_' + $destination] = @{
                confirmado = $reply.Status -eq [Net.NetworkInformation.IPStatus]::Success
                status = [string]$reply.Status; tempo_ms = $reply.RoundtripTime
            }
        } catch {
            $report.consultas['ping_' + $destination] = @{ confirmado = $false; status = 'erro_icmp' }
        } finally { $ping.Dispose() }
    }
    # No -Credential: the scheduled process identity authenticates every call.
    # Authority explicitly requests Kerberos; no NTLM retry or IP fallback.
    $wmi = @{ ComputerName = 'sirius.galaxia.local'; Namespace = 'root\cimv2'
        Authority = 'Kerberos:GALAXIA\SIRIUS'; Authentication = 'PacketPrivacy'
        Impersonation = 'Impersonate'; ErrorAction = 'Stop' }
    Measure-Probe 'sistema_operacional' {
        $os = Get-WmiObject @wmi -Class Win32_OperatingSystem
        if (-not $os.Caption -or -not $os.LastBootUpTime) { throw 'Sistema incompleto.' }
        $boot = $os.ConvertToDateTime($os.LastBootUpTime)
        @{ sistema = $os.Caption; versao = $os.Version
           uptime_horas = [Math]::Round(((Get-Date) - $boot).TotalHours, 2) }
    }
    Measure-Probe 'memoria_e_modelo' {
        $system = Get-WmiObject @wmi -Class Win32_ComputerSystem
        if ($system.Name -ine 'SIRIUS' -or $system.TotalPhysicalMemory -le 0) { throw 'Inventario divergente.' }
        @{ identidade_alvo_confere = $true; memoria_gib = [Math]::Round($system.TotalPhysicalMemory / 1GB, 2)
           fabricante = $system.Manufacturer; modelo = $system.Model; processadores = $system.NumberOfProcessors }
    }
    Measure-Probe 'cpu' {
        $processors = @(Get-WmiObject @wmi -Class Win32_Processor)
        if ($processors.Count -eq 0) { throw 'CPU ausente.' }
        @($processors | Select-Object Name, LoadPercentage)
    }
    Measure-Probe 'discos' {
        $disks = @(Get-WmiObject @wmi -Class Win32_LogicalDisk -Filter 'DriveType=3')
        if ($disks.Count -eq 0) { throw 'Discos ausentes.' }
        @($disks | ForEach-Object {
            if ($_.Size -le 0 -or $null -eq $_.FreeSpace) { throw 'Disco incompleto.' }
            @{ unidade = $_.DeviceID; total_gib = [Math]::Round($_.Size / 1GB, 2)
               livre_gib = [Math]::Round($_.FreeSpace / 1GB, 2) }
        })
    }
    $svcDiag = New-ServiceDiagnostic
    Measure-Probe 'servicos' {
        $services = @(Get-WmiObject @wmi -Class Win32_Service)
        $svcDiag.consulta_concluida = $true
        $svcDiag.quantidade = $services.Count
        $svcDiag.etapa = 'validacao'
        if ($services.Count -eq 0) {
            $svcDiag.motivo = 'lista_vazia'
            throw 'Servicos ausentes.'
        }
        $svcDiag.motivo = 'erro_leitura_campos'
        $emptyName = 0
        $emptyState = 0
        $emptyMode = 0
        $invalidRows = 0
        $details = @()
        $svcDiag.bits_visivel = $false
        $svcDiag.netlogon_visivel = $false
        foreach ($service in $services) {
            $missing = @()
            if ($service.Name -eq 'BITS') { $svcDiag.bits_visivel = $true }
            if ($service.Name -eq 'Netlogon') { $svcDiag.netlogon_visivel = $true }
            if (-not $service.Name) { $emptyName++; $missing += 'Name' }
            if (-not $service.State) { $emptyState++; $missing += 'State' }
            if (-not $service.StartMode) { $emptyMode++; $missing += 'StartMode' }
            if ($missing.Count -gt 0) {
                $invalidRows++
                if ($details.Count -lt 10) {
                    # Diagnostic disclosure is limited to incomplete service names
                    # and fixed property names, never accounts or command lines.
                    $details += [ordered]@{ nome = $service.Name; faltam = $missing }
                }
            }
        }
        $svcDiag.incompletos = $details
        $svcDiag.detalhes_omitidos = $invalidRows - $details.Count
        $svcDiag.linhas_completas = $services.Count - $invalidRows
        $svcDiag.linhas_incompletas = $invalidRows
        $svcDiag.sem_nome = $emptyName
        $svcDiag.sem_estado = $emptyState
        $svcDiag.sem_modo_inicio = $emptyMode
        if ($invalidRows -gt 0) {
            $svcDiag.motivo = 'campos_incompletos'
            throw 'Dados de servicos incompletos.'
        }
        $svcDiag.etapa = 'contagem_bitdefender'
        $svcDiag.motivo = 'erro_contagem'
        $bitdefender = @($services | Where-Object { $_.Name -match 'Bitdefender' -or $_.DisplayName -match 'Bitdefender' })
        $summary = @{ quantidade = $services.Count; nome_estado_inicio_confirmados = $true
           bitdefender_servicos = $bitdefender.Count
           bitdefender_em_execucao = @($bitdefender | Where-Object { $_.State -eq 'Running' }).Count }
        $svcDiag.etapa = 'fim'
        $svcDiag.motivo = 'ok'
        $summary
    } -Diagnostic $svcDiag
    $report.piloto_confirmado = @($report.consultas.Values | Where-Object { -not $_.confirmado }).Count -eq 0
} catch {
    $report['falha_precondicao'] = @{ tipo = $_.Exception.GetType().Name
        hresult = ('0x{0:X8}' -f $_.Exception.HResult) }
} finally {
    $report['finalizado_em_utc'] = [DateTime]::UtcNow.ToString('o')
    # The launcher reads only after the task exits; a partial file is never success.
    $report | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $OutputPath -Encoding UTF8
}
if ($report.piloto_confirmado) { exit 0 } else { exit 1 }
