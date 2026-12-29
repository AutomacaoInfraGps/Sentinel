[CmdletBinding()]
param([switch]$Executar, [ValidateRange(5, 180)][int]$AguardarSegundos = 60,
      [ValidatePattern('^[a-f0-9]{32}$')][string]$Resultado)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
$base = Join-Path $env:ProgramData 'SentinelGmsaPilot'

function Read-Pilot([string]$Id) {
    $taskName = 'SentinelGmsaPilot_' + $Id
    $task = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
    if ($task.State -eq 'Running') {
        @{ em_andamento = $true; execucao = $Id; orientacao = 'Consultar novamente com -Resultado.' } | ConvertTo-Json
        return
    }
    $info = Get-ScheduledTaskInfo -TaskName $taskName
    $path = Join-Path (Join-Path (Join-Path $base $Id) 'resultado') 'relatorio.json'
    if (Test-Path -LiteralPath $path) {
        $report = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($report.execucao -ne $Id) { throw 'Relatorio divergente.' }
        $report.piloto_confirmado = $report.piloto_confirmado -and $info.LastTaskResult -eq 0
        $report | Add-Member -NotePropertyName resultado_tarefa -NotePropertyValue $info.LastTaskResult
        $report | ConvertTo-Json -Depth 12
    } else {
        @{ piloto_confirmado = $false; execucao = $Id; etapa = 'inicio_tarefa_gmsa'
           resultado_tarefa = $info.LastTaskResult
           orientacao = 'Conferir uso da gMSA no Rigel, logon em lote e permissoes locais. Nao informe senha.' } | ConvertTo-Json
    }
}
if ($Resultado) { Read-Pilot $Resultado; return }
if (-not $Executar) {
    @{ alvo = 'sirius.galaxia.local'; ip = '10.254.12.11'; conta = 'GALAXIA\gmsaRigelMon$'
       tecnologia = 'WMI_DCOM_Kerberos'; tarefa_sem_recorrencia = $true
       instrucao = 'Use -Executar em PowerShell elevado no Rigel.' } | ConvertTo-Json
    return
}
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Abra o PowerShell como administrador no Rigel.'
}
$sid = ([Security.Principal.NTAccount]::new('GALAXIA\gmsaRigelMon$')).Translate([Security.Principal.SecurityIdentifier])
if (Get-Command Test-ADServiceAccount -ErrorAction SilentlyContinue) {
    if (-not (Test-ADServiceAccount -Identity 'gmsaRigelMon')) { throw 'gMSA nao disponivel no Rigel.' }
}
# New private workspace: only Administrators/SYSTEM can change executable code.
if (Test-Path -LiteralPath $base) {
    if ((Get-Item -LiteralPath $base).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Diretorio do piloto nao pode ser um link.'
    }
} else { New-Item -ItemType Directory -Path $base | Out-Null }
$acl = New-Object Security.AccessControl.DirectorySecurity
$acl.SetAccessRuleProtection($true, $false)
$acl.SetOwner([Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'))
foreach ($entry in @(@('S-1-5-18', 'FullControl'), @('S-1-5-32-544', 'FullControl'), @($sid.Value, 'ReadAndExecute'))) {
    $rule = [Security.AccessControl.FileSystemAccessRule]::new(
        [Security.Principal.SecurityIdentifier]::new($entry[0]), $entry[1], 'ContainerInherit,ObjectInherit', 'None', 'Allow')
    $acl.AddAccessRule($rule)
}
Set-Acl -LiteralPath $base -AclObject $acl
$id = [Guid]::NewGuid().ToString('N')
$folder = Join-Path $base $id
New-Item -ItemType Directory -Path $folder | Out-Null
$output = Join-Path $folder 'resultado'
New-Item -ItemType Directory -Path $output | Out-Null
$resultAcl = Get-Acl -LiteralPath $output
$resultAcl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
    $sid, 'Modify', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
Set-Acl -LiteralPath $output -AclObject $resultAcl
$worker = Join-Path $folder 'worker.ps1'
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'Test-SiriusGmsaWorker.ps1') -Destination $worker
$executable = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$arguments = '-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -OutputPath "{1}" -RunId "{2}" -ExpectedSid "{3}"' -f
    $worker, (Join-Path $output 'relatorio.json'), $id, $sid.Value
$action = New-ScheduledTaskAction -Execute $executable -Argument $arguments -WorkingDirectory $folder
# Password here is the managed logon TYPE, never an entered/stored password.
$account = New-ScheduledTaskPrincipal -UserId 'GALAXIA\gmsaRigelMon$' -LogonType Password -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 3) -MultipleInstances IgnoreNew
$taskName = 'SentinelGmsaPilot_' + $id
Register-ScheduledTask -TaskName $taskName -Action $action -Principal $account -Settings $settings | Out-Null
Start-ScheduledTask -TaskName $taskName
$deadline = [DateTime]::UtcNow.AddSeconds($AguardarSegundos)
do {
    Start-Sleep -Seconds 1
    $state = Get-ScheduledTask -TaskName $taskName
    $info = Get-ScheduledTaskInfo -TaskName $taskName
    if ($state.State -ne 'Running' -and $info.LastRunTime.Year -gt 2000) { break }
} while ([DateTime]::UtcNow -lt $deadline)
Read-Pilot $id
# Keep this single-use task and restricted report for review; no auto-cleanup.
