[CmdletBinding()]
param([string]$ReviewedDatabase,[switch]$Retomar,[string]$BackupDirectory,[switch]$SomentePlano)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
if ($SomentePlano) {
    'Conferir ensaio nativo retido, destino vazio, conta/acao atual e origem.'
    'Backup SQL e XMLs privados; pausar apenas V1/web; congelar SQLite por leitura sob lock.'
    'Aplicar 062; carregar uma vez e conferir integralmente; selecionar SQL e retomar tarefas.'
    'Preservar acao, conta, argumentos e fontes. Retomar nunca chama apply nem DDL.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL') {throw 'Execute no Rigel.'}
if (-not $Retomar -and $ReviewedDatabase -cnotmatch '^sentinel_alertad_v1_selection_[0-9]{8}_[0-9]{6}_[0-9]{3}$') {
    throw 'Informe o novo isolado de selecao aprovado.'
}
$root='C:\Automacao'
$backupRoot='E:\Sentinel\PostgreSQL\backups'
$python=Join-Path $root '.venv31410\Scripts\python.exe'
$helper=Join-Path $root 'scripts\database\activate_alertad_v1.py'
$identity=[Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([Security.Principal.WindowsPrincipal]::new($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Abra PowerShell elevado na conta Windows da web.'
}
function Sid([string]$Account) {
    if ($Account -match '^S-1-') {return $Account}
    return ([Security.Principal.NTAccount]::new($Account).Translate([Security.Principal.SecurityIdentifier])).Value
}
function Invoke-Helper([string]$Operation) {
    $arguments=@($Operation,'--directory',$folder)
    if ($Operation -eq 'preflight') {$arguments+=@('--reviewed-database',$ReviewedDatabase)}
    $output=& $python -B -X utf8 $helper @arguments
    $status=$LASTEXITCODE
    if ($status -ne 0) {$output|Write-Host; throw 'Conferencia do V1 nao confirmada.'}
    return (($output -join "`n")|ConvertFrom-Json)
}
function Assert-Task($Task,$Plan) {
    $actions=@($Task.Actions)
    if ((Sid $Task.Principal.UserId) -ne $identity.User.Value -or $actions.Count -ne 1 -or
        $actions[0].Execute -cne $Plan.execute -or $actions[0].Arguments -cne $Plan.arguments -or
        [string]$actions[0].WorkingDirectory -cne $Plan.working_directory -or
        [string]$Task.Principal.LogonType -cne $Plan.logon_type -or
        [string]$Task.Principal.RunLevel -cne $Plan.run_level) {throw 'Tarefa V1 divergente.'}
}
Set-Location -LiteralPath $root
$stage='preflight'
$folder=$null
try {
    & $python -B -X utf8 -c 'from scripts.database.postgresql_backup import runtime_guard; runtime_guard()'
    if ($LASTEXITCODE -ne 0) {throw 'Contexto nao confirmado.'}
    $web=Get-ScheduledTask -TaskName 'AutomacaoWebStartup'
    if ((Sid $web.Principal.UserId) -ne $identity.User.Value) {throw 'Conta da web divergente.'}
    if ($Retomar) {
        if ([string]::IsNullOrWhiteSpace($BackupDirectory)) {throw 'Informe a pasta do corte anterior.'}
        $folder=[IO.Path]::GetFullPath($BackupDirectory)
        $item=Get-Item -LiteralPath $folder -Force
        if ($item.Parent.FullName -ine $backupRoot -or $item.Name -cnotmatch '^alertad-v1-cutover-[0-9]{8}_[0-9]{6}_[0-9]{3}$' -or
            -not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {throw 'Pasta de corte divergente.'}
        # Helper checks private ACL, backup integrity and provenance before starting anything.
        $plan=Get-Content -LiteralPath (Join-Path $folder 'worker-plan.json') -Raw -Encoding UTF8|ConvertFrom-Json
        $worker=Get-ScheduledTask -TaskName $plan.task_name -TaskPath $plan.task_path
        Assert-Task $worker $plan
    } else {
        if (-not $web.Settings.Enabled) {throw 'Tarefa web desabilitada.'}
        $wrapper=Join-Path $root 'services\alertad_v1\scripts\run_worker.ps1'
        $candidates=@(Get-ScheduledTask|Where-Object {
            $_.Settings.Enabled -and @($_.Actions).Count -eq 1 -and
            $_.Actions[0].PSObject.Properties['Execute'] -and $_.Actions[0].PSObject.Properties['Arguments'] -and
            ([string]$_.Actions[0].Arguments).IndexOf($wrapper,[StringComparison]::OrdinalIgnoreCase) -ge 0
        })
        if ($candidates.Count -ne 1) {throw 'Tarefa V1 nao identificada de forma unica.'}
        $worker=$candidates[0]
        if ((Sid $worker.Principal.UserId) -ne $identity.User.Value) {throw 'Conta da tarefa V1 divergente.'}
        $plan=[ordered]@{version=1;task_name=[string]$worker.TaskName;task_path=[string]$worker.TaskPath;
            principal_sid=$identity.User.Value;execute=[string]$worker.Actions[0].Execute;
            arguments=[string]$worker.Actions[0].Arguments;working_directory=[string]$worker.Actions[0].WorkingDirectory;
            logon_type=[string]$worker.Principal.LogonType;run_level=[string]$worker.Principal.RunLevel}
        foreach ($path in @($root,(Join-Path $root 'instance'),'E:\Sentinel','E:\Sentinel\PostgreSQL',$backupRoot)) {
            $item=Get-Item -LiteralPath $path -Force
            if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {throw 'Diretorio divergente.'}
        }
        $folder=Join-Path $backupRoot ('alertad-v1-cutover-'+(Get-Date -Format 'yyyyMMdd_HHmmss_fff'))
        New-Item -ItemType Directory -Path $folder|Out-Null
        $acl=Get-Acl -LiteralPath $folder
        $acl.SetAccessRuleProtection($true,$false)
        foreach ($entry in @($identity.User.Value,'S-1-5-18','S-1-5-32-544')|Select-Object -Unique) {
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
                [Security.Principal.SecurityIdentifier]::new($entry),'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
        }
        Set-Acl -LiteralPath $folder -AclObject $acl
        $plan|ConvertTo-Json|Set-Content -LiteralPath (Join-Path $folder 'worker-plan.json') -Encoding UTF8
        Export-ScheduledTask -TaskName $worker.TaskName -TaskPath $worker.TaskPath|
            Set-Content -LiteralPath (Join-Path $folder 'worker-task.xml') -Encoding UTF8
        Export-ScheduledTask -TaskName $web.TaskName -TaskPath $web.TaskPath|
            Set-Content -LiteralPath (Join-Path $folder 'web-task.xml') -Encoding UTF8
        Invoke-Helper 'preflight'|ConvertTo-Json -Depth 5|Write-Host
    }
    $word=if ($Retomar) {'RETOMAR SQL'} else {'ATIVAR SQL'}
    if ((Read-Host ('Ensaio aprovado e outros escritores pausados? Digite '+$word)) -cne $word) {throw 'Ativacao nao solicitada.'}
    if (-not $Retomar) {
        $stage='backup_atual'
        $raw=& $python -B -X utf8 (Join-Path $root 'scripts\database\postgresql_backup.py') --backup
        if ($LASTEXITCODE -ne 0) {$raw|Write-Host; throw 'Backup nao confirmado.'}
        $backup=($raw -join "`n")|ConvertFrom-Json
        if (-not $backup.backup_confirmado) {throw 'Backup nao confirmado.'}
        $raw|Set-Content -LiteralPath (Join-Path $folder 'backup.json') -Encoding UTF8
        $raw|Write-Host
        $stage='pausa_v1_e_web'
        Assert-Task (Get-ScheduledTask -TaskName $worker.TaskName -TaskPath $worker.TaskPath) $plan
        Disable-ScheduledTask -TaskName $worker.TaskName -TaskPath $worker.TaskPath|Out-Null
        if ((Get-ScheduledTask -TaskName $worker.TaskName -TaskPath $worker.TaskPath).State -eq 'Running') {
            Stop-ScheduledTask -TaskName $worker.TaskName -TaskPath $worker.TaskPath
        }
        Disable-ScheduledTask -TaskName 'AutomacaoWebStartup'|Out-Null
        & (Join-Path $root 'servico_web.ps1') -Action stop -ProjectDir $root -Port 5000
        $stopLimit=(Get-Date).AddSeconds(30)
        while ((Get-ScheduledTask -TaskName $worker.TaskName -TaskPath $worker.TaskPath).State -eq 'Running') {
            if ((Get-Date) -ge $stopLimit) {throw 'Parada da tarefa V1 nao confirmada.'}
            Start-Sleep -Seconds 1
        }
        # An orphan holding the legacy lock prevents capture; never kill by a broad name match.
        $stage='copia_fresca'
        Invoke-Helper 'capture'|ConvertTo-Json -Depth 5|Write-Host
        $stage='schema_062'
        & 'C:\Program Files\PostgreSQL\18\bin\psql.exe' -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d sentinel -W -v ON_ERROR_STOP=1 -f (Join-Path $root 'scripts\database\sql\062_alertad_v1_cutover.sql')
        if ($LASTEXITCODE -ne 0) {throw 'Schema nao confirmado.'}
        $stage='carga_unica'
        Invoke-Helper 'apply'|ConvertTo-Json -Depth 5|Write-Host
    }
    $started=Test-Path -LiteralPath (Join-Path $folder 'runtime-started.json')
    if ($started) {
        $stage='conferencia_runtime_existente'
        Invoke-Helper 'verify-runtime'|ConvertTo-Json|Write-Host
    } else {
        $stage='conferencia_e_selecao'
        Invoke-Helper 'select'|ConvertTo-Json|Write-Host
    }
    $stage='retomada_sql'
    Invoke-Helper 'mark-started'|ConvertTo-Json|Write-Host
    $worker=Get-ScheduledTask -TaskName $plan.task_name -TaskPath $plan.task_path
    Assert-Task $worker $plan
    Enable-ScheduledTask -TaskName $worker.TaskName -TaskPath $worker.TaskPath|Out-Null
    if ($worker.State -ne 'Running') {Start-ScheduledTask -TaskName $worker.TaskName -TaskPath $worker.TaskPath}
    Enable-ScheduledTask -TaskName 'AutomacaoWebStartup'|Out-Null
    & (Join-Path $root 'servico_web.ps1') -Action start -ProjectDir $root -Port 5000
    $stage='saude_sql_e_http'
    $confirmed=$false
    $deadline=(Get-Date).AddSeconds(120)
    while ((Get-Date) -lt $deadline) {
        $health=Invoke-Helper 'health'
        $http=$false
        try {$http=(Invoke-WebRequest 'http://127.0.0.1:5000/healthz' -UseBasicParsing -TimeoutSec 3).StatusCode -eq 200} catch {}
        if ($http -and $health.ativacao_confirmada) {$confirmed=$true; $health|ConvertTo-Json|Write-Host; break}
        Start-Sleep -Seconds 3
    }
    if (-not $confirmed) {throw 'Saude SQL/coleta ou HTTP nao confirmados; preserve selecao.'}
    Write-Output 'AlertAD V1 em PostgreSQL exclusivo; leitura Event Log, worker SQL e HTTP confirmados.'
    Write-Output ('Backup, fontes e XMLs preservados: '+$folder)
    Write-Output 'Conferir painel/sino e entregas reais habituais. V2 nao alterado. Nao repetir carga nem remover marcadores.'
} catch {
    Write-Output ('Ativacao interrompida na etapa: '+$stage)
    if ($folder) {Write-Output ('Pasta preservada: '+$folder)}
    throw 'Preserve fontes, backup, tarefas e selecao. Envie etapa/retorno; Retomar nunca repete carga.'
}
