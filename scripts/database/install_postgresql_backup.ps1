[CmdletBinding()]
param([switch]$Instalar, [switch]$SomentePlano, [string]$RetomarBackup, [switch]$SenhaPopup,
      [switch]$SomenteAgendar)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($SomentePlano) {
    Write-Output 'Confere leitura com a credencial collector existente; nao concede permissoes.'
    Write-Output 'Com -Instalar: cria pasta restrita, backup e restauracao comparada em banco novo.'
    Write-Output 'Depois registra backup diario as 02:30 na mesma conta Windows da tarefa web.'
    Write-Output 'Sem parar producao, reiniciar servidor, remover arquivos ou criar roles SQL.'
    Write-Output '-RetomarBackup reutiliza manifesto/dump existentes; -SenhaPopup permite colar a senha SQL.'
    Write-Output '-SomenteAgendar valida recibo de restauracao existente e retoma apenas a tarefa Windows.'
    return
}
if ($SomenteAgendar -and (-not $Instalar -or -not $RetomarBackup)) {
    throw '-SomenteAgendar exige -Instalar e -RetomarBackup.'
}

function Register-BackupTask {
    param([string]$TaskName, $Action, $Trigger, $Settings,
          [PSCredential]$Credential, [string]$UserName)
    $password = $null
    try {
        $password = $Credential.GetNetworkCredential().Password
        $registered = Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger `
            -Settings $Settings -User $UserName -Password $password -RunLevel Highest `
            -Description 'Backup logico PostgreSQL Sentinel; DPAPI da conta web; sem exclusao automatica.' `
            -ErrorAction Stop
        if ($null -eq $registered) { throw 'Tarefa nao retornada pelo agendador.' }
    } catch {
        $code = $_.Exception.HResult.ToString('X8')
        throw ('Cadastro da tarefa nao confirmado. Codigo Windows: ' + $code +
            '. Use a senha WINDOWS da conta exibida, nao senha SQL nem PIN. Backup e restauracao preservados.')
    } finally { $password = $null }
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or
    ($env:SENTINEL_RUNTIME_MODE -and $env:SENTINEL_RUNTIME_MODE -ne 'production')) {
    throw 'Execute no Rigel de producao.'
}
$root = 'C:\Automacao'
$python = Join-Path $root '.venv31410\Scripts\python.exe'
$script = Join-Path $root 'scripts\database\postgresql_backup.py'
$folder = 'E:\Sentinel\PostgreSQL\backups\automatico'
$taskName = 'SentinelPostgreSQLBackupDaily'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$web = Get-ScheduledTask -TaskName 'AutomacaoWebStartup'
$webSid = if ($web.Principal.UserId -match '^S-1-') {
    $web.Principal.UserId
} else {
    ([Security.Principal.NTAccount]::new($web.Principal.UserId)).Translate(
        [Security.Principal.SecurityIdentifier]).Value
}
if ($webSid -ne $identity.User.Value) { throw 'Execute na mesma conta Windows da tarefa web, para ler o DPAPI.' }
$service = Get-CimInstance Win32_Service -Filter "Name='postgresql-sentinel-18'"
if ($service.State -ne 'Running' -or $service.StartMode -ne 'Auto' -or
    $service.PathName -notmatch [regex]::Escape('E:\Sentinel\PostgreSQL\data')) {
    throw 'Servico Sentinel indisponivel ou configuracao divergente.'
}
foreach ($path in @($python, $script, 'C:\Program Files\PostgreSQL\18\bin\pg_dump.exe',
                    'C:\Program Files\PostgreSQL\18\bin\pg_restore.exe')) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw 'Dependencia ausente.' }
}
Push-Location $root
try {
    & $python -B -X utf8 $script --preflight
    if ($LASTEXITCODE -ne 0) { throw 'Preflight nao aprovado. Envie o JSON acima; nenhuma permissao foi alterada.' }
    if (-not $Instalar) { return }
    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
        throw 'A tarefa de backup ja existe. Nao foi sobrescrita.'
    }
    if ($RetomarBackup) {
        $manifest = [IO.Path]::GetFullPath($RetomarBackup)
        if ([IO.Path]::GetDirectoryName($manifest) -ine $folder -or
            [IO.Path]::GetFileName($manifest) -cnotmatch '^sentinel-[0-9]{8}T[0-9]{12}Z\.json$') {
            throw 'Manifesto fora da pasta automatica ou nome inesperado.'
        }
    } else {
        foreach ($path in @('E:\Sentinel', 'E:\Sentinel\PostgreSQL', 'E:\Sentinel\PostgreSQL\backups')) {
            $item = Get-Item -LiteralPath $path -Force
            if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                throw 'Pasta de backup ausente ou redirecionada.'
            }
        }
        if (Test-Path -LiteralPath $folder) {
            $item = Get-Item -LiteralPath $folder -Force
            if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                throw 'Pasta automatica invalida.'
            }
        } else { New-Item -ItemType Directory -Path $folder | Out-Null }
        $acl = [Security.AccessControl.DirectorySecurity]::new()
        $acl.SetAccessRuleProtection($true, $false)
        foreach ($sid in @($identity.User.Value, 'S-1-5-18', 'S-1-5-32-544') | Select-Object -Unique) {
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
                [Security.Principal.SecurityIdentifier]::new($sid), 'FullControl',
                'ContainerInherit,ObjectInherit', 'None', 'Allow'))
        }
        Set-Acl -LiteralPath $folder -AclObject $acl
        $raw = & $python -B -X utf8 $script --backup
        $raw | Write-Output
        if ($LASTEXITCODE -ne 0) { throw 'Backup nao confirmado. Tarefa nao instalada.' }
        $backup = ($raw -join "`n") | ConvertFrom-Json
        if ($backup.backup_confirmado -ne $true -or
            $backup.arquivo -cnotmatch '^sentinel-[0-9]{8}T[0-9]{12}Z\.dump$') {
            throw 'Resposta de backup inesperada.'
        }
        $manifest = Join-Path $folder ([IO.Path]::ChangeExtension($backup.arquivo, '.json'))
    }
    if ($SomenteAgendar) {
        $restoreArguments = @('--check-restore-receipt', $manifest)
    } else {
        $restoreArguments = @('--test-restore', $manifest)
        if ($SenhaPopup) { $restoreArguments += '--password-gui' }
    }
    $raw = & $python -B -X utf8 $script @restoreArguments
    $raw | Write-Output
    if ($LASTEXITCODE -ne 0) { throw 'Restauracao nao confirmada. Tarefa nao instalada; preserve o backup e o banco isolado.' }
    $restore = ($raw -join "`n") | ConvertFrom-Json
    if ($restore.restauracao_isolada_confirmada -ne $true) { throw 'Conferencia da restauracao nao confirmada.' }

    # Password logon is intentional: S4U does not provide the same DPAPI context.
    $credential = Get-Credential -UserName $identity.Name -Message 'SENHA WINDOWS desta conta (nao senha SQL nem PIN), para o backup diario com DPAPI.' -ErrorAction Stop
    if ($null -eq $credential) { throw 'Cadastro da tarefa cancelado. Backup e ensaio foram preservados.' }
    $credentialSid = ([Security.Principal.NTAccount]::new($credential.UserName)).Translate(
        [Security.Principal.SecurityIdentifier]).Value
    if ($credentialSid -ne $identity.User.Value) { throw 'Conta Windows diferente da tarefa web.' }
    $action = New-ScheduledTaskAction -Execute $python -Argument (
        '-B -X utf8 "' + $script + '" --backup') -WorkingDirectory $root
    $trigger = New-ScheduledTaskTrigger -Daily -At '02:30'
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -RestartCount 3 `
        -RestartInterval (New-TimeSpan -Minutes 5)
    try {
        Register-BackupTask -TaskName $taskName -Action $action -Trigger $trigger `
            -Settings $settings -Credential $credential -UserName $identity.Name
    } finally { $credential = $null }
    $installed = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
    $info = $installed | Get-ScheduledTaskInfo -ErrorAction Stop
    $before = $info.LastRunTime
    Start-ScheduledTask -TaskName $taskName -ErrorAction Stop
    $deadline = (Get-Date).AddSeconds(60)
    $completed = $false
    do {
        Start-Sleep -Seconds 1
        $installed = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop
        $info = $installed | Get-ScheduledTaskInfo -ErrorAction Stop
        if ($info.LastRunTime -gt $before -and $installed.State -ne 'Running') {
            if ($info.LastTaskResult -ne 0) {
                throw 'Tarefa instalada, mas a execucao agendada falhou. Nao reinstale; envie o ultimo codigo da tarefa.'
            }
            $completed = $true
            break
        }
    } while ((Get-Date) -lt $deadline)
    if (-not $completed) {
        throw 'Tarefa instalada e acionada; conclusao ainda nao confirmada em 60 segundos. Nao reinstale.'
    }
    [ordered]@{
        backup_diario_instalado = [bool]$installed.Settings.Enabled
        horario_local = '02:30'
        proxima_execucao = $info.NextRunTime.ToString('o')
        primeiro_backup_confirmado = $true
        primeira_restauracao_isolada_confirmada = $true
        execucao_pelo_agendador_confirmada = $true
        banco_isolado = $restore.banco_isolado
        producao_interrompida = $false
        reinicio_executado = $false
        arquivos_antigos_removidos = $false
    } | ConvertTo-Json
} finally { Pop-Location }
