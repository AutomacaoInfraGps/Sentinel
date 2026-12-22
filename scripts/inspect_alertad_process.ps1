<# Executar NA origem suspeita. Somente leitura do log local; nao consulta AD ou hosts remotos. #>
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][ValidatePattern('^[^\\/@\s]+$')][string]$AccountName,
    [string]$AccountDomain,
    [ValidateSet('Security','ForwardedEvents')][string]$LogName='Security',
    [string]$From='2026-11-26T09:00:00-03:00',
    [string]$To='2026-11-26T12:00:00-03:00',
    [ValidateRange(1,500000)][int]$MaxScan=100000,
    [switch]$AsJson
)
$ErrorActionPreference='Stop'
if ($From -notmatch '(Z|[+-]\d{2}:\d{2})$' -or $To -notmatch '(Z|[+-]\d{2}:\d{2})$') {
    throw 'From/To precisam conter fuso explicito.'
}
$start=[DateTimeOffset]::Parse($From,[Globalization.CultureInfo]::InvariantCulture)
$end=[DateTimeOffset]::Parse($To,[Globalization.CultureInfo]::InvariantCulture)
if ($end -le $start -or ($end-$start).TotalHours -gt 6) { throw 'Escolha um periodo positivo de ate seis horas.' }
$records=New-Object 'System.Collections.Generic.List[object]'
$scanned=0
$parseErrors=0
$noMatchingEvents=$false
try {
    Get-WinEvent -FilterHashtable @{
        LogName=$LogName; Id=@(4625,4648); StartTime=$start.UtcDateTime; EndTime=$end.UtcDateTime
    } -MaxEvents $MaxScan -ErrorAction Stop | ForEach-Object {
        $scanned++
        try {
            [xml]$xml=$_.ToXml()
            $fields=@{}
            foreach ($field in $xml.Event.EventData.Data) { $fields[[string]$field.Name]=[string]$field.'#text' }
            # Credencial UTILIZADA, nao o usuario que executou o processo.
            if ($fields['TargetUserName'] -ieq $AccountName -and
                (-not $AccountDomain -or $fields['TargetDomainName'] -ieq $AccountDomain)) {
            $eventId=[int]$xml.Event.System.EventID
            $processName=$fields['ProcessName']
            if ([string]::IsNullOrWhiteSpace($processName) -or $processName -eq '-') { $processName=$null }
            $processId=$null
            $rawId=$fields['ProcessId']
            if ($rawId -match '^0x[0-9a-fA-F]+$') { $processId=[Convert]::ToInt64($rawId.Substring(2),16) }
            elseif ($rawId -match '^\d+$') { $processId=[Int64]$rawId }
            if ($processId -eq 0) { $processId=$null }
            # Nunca usar System/Execution/ProcessID: ele pode ser o PID do emissor do log.
            $records.Add([PSCustomObject][ordered]@{
                TimeUtc=([DateTimeOffset]::Parse([string]$xml.Event.System.TimeCreated.SystemTime)).UtcDateTime.ToString('o')
                Computer=[string]$xml.Event.System.Computer
                EventId=$eventId
                RecordId=[Int64]$xml.Event.System.EventRecordID
                TargetDomain=$fields['TargetDomainName']
                ProcessName=$processName
                HistoricalProcessId=$processId
                TargetServer=$fields['TargetServerName']
                SourceAddress=$fields['IpAddress']
                SourceWorkstation=if ($fields['WorkstationName']) { $fields['WorkstationName'] } else { $fields['Workstation'] }
                Status=$fields['Status']
                SubStatus=$fields['SubStatus']
                Evidence=if ($eventId -eq 4648) { 'explicit_credentials_attempt_not_authentication_result' } else { 'failed_logon_reported_process_may_be_intermediary' }
            })
            }
        } catch { $parseErrors++ }
    }
} catch {
    if ($_.FullyQualifiedErrorId -like 'NoMatchingEventsFound*') { $noMatchingEvents=$true }
    else { throw 'Nao foi possivel ler o log local. Confira permissao e disponibilidade; nenhum host remoto foi consultado.' }
}
$result=[PSCustomObject][ordered]@{
    LogName=$LogName; FromUtc=$start.UtcDateTime.ToString('o'); ToUtc=$end.UtcDateTime.ToString('o')
    Scanned=$scanned; Matched=$records.Count; ScanLimitReached=($scanned -ge $MaxScan)
    ParseErrors=$parseErrors; NoMatchingEventIds=$noMatchingEvents; Records=@($records.ToArray())
}
if ($AsJson) { $result | ConvertTo-Json -Depth 5; return }
Write-Output ('Eventos examinados: {0}; registros da conta: {1}; erros de leitura XML: {2}.' -f $scanned,$records.Count,$parseErrors)
if ($result.ScanLimitReached) { Write-Warning 'Limite atingido; o recorte pode estar incompleto. MaxScan limita eventos examinados, nao apenas os da conta.' }
if ($records.Count -eq 0) {
    Write-Output 'Nenhum registro da conta encontrado. Isso nao prova ausencia: auditoria, retencao, dominio e encaminhamento podem limitar os dados.'
    return
}
Write-Output 'Processos informados nos eventos, por computador e tipo:'
$records | Group-Object Computer,EventId,ProcessName | Sort-Object Count -Descending |
    Select-Object Count,Name | Format-Table -AutoSize -Wrap
Write-Output 'Amostra de ate 20 registros (horarios UTC):'
$records | Select-Object -First 20 TimeUtc,Computer,EventId,TargetDomain,ProcessName,HistoricalProcessId,TargetServer |
    Format-Table -AutoSize -Wrap
Write-Output 'PID e historico: nao compare com processos atuais. 4648 indica uso explicito de credenciais, nao sucesso/falha; 4625 pode apontar um intermediario.'
Write-Output 'Somente terminal local. Nao foram consultadas linhas de comando, senhas, tarefas, servicos, AD ou Graph.'
