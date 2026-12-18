[CmdletBinding()]
param([switch]$SomentePlano, [switch]$Retomar, [string]$BackupDirectory)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($SomentePlano) {
    Write-Output 'Confere contas web/worker e historico fechado; backup PostgreSQL novo validado.'
    Write-Output 'Desabilita tarefas e aguarda worker terminar, sem matar atualizacoes; para web e segura lock do worker.'
    Write-Output 'Congela SQLite com WAL; prepara referencias DPAPI; 051; carga unica; compara todos os campos.'
    Write-Output 'Seleciona SQL; inicia web/worker; confere HTTP e resultado da tarefa. Nenhum switch de teste e consultado.'
    Write-Output 'Retomar confere SQL antes de escrever; commit incerto nunca autoriza replay automatico.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or ($env:SENTINEL_RUNTIME_MODE -and $env:SENTINEL_RUNTIME_MODE -ne 'production')) {
    throw 'Execute somente no Rigel de producao.'
}
$root = 'C:\Automacao'
$backupRoot = 'E:\Sentinel\PostgreSQL\backups'
$automatic = Join-Path $backupRoot 'automatico'
$python = Join-Path $root '.venv31410\Scripts\python.exe'
$migration = Join-Path $root 'scripts\database\migrate_switch_update_jobs.py'
$backupScript = Join-Path $root 'scripts\database\postgresql_backup.py'
$service = Join-Path $root 'servico_web.ps1'
$source = Join-Path $root 'data\switch_updates\scheduled_updates.sqlite3'
$workerLock = Join-Path $root 'data\switch_updates\switch_update_worker.lock'
$required = Join-Path $root 'instance\switch-update-jobs-sql-only.json'
$config = Join-Path $root 'instance\switch-update-jobs-storage.json'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([Security.Principal.WindowsPrincipal]::new($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Abra PowerShell elevado na conta Windows da web e do worker.'
}

function Invoke-JsonPython {
    param([string]$Script, [string[]]$Arguments, [string]$Interpreter = $python)
    $lines = @(& $Interpreter -B -X utf8 $Script @Arguments)
    $status = $LASTEXITCODE
    $lines | Write-Host
    if ($status -ne 0) { throw 'Operacao nao confirmada; preserve o retorno sanitizado acima.' }
    return (($lines -join "`n") | ConvertFrom-Json)
}
function Invoke-Migration {
    param([string[]]$Arguments)
    return (Invoke-JsonPython $migration $Arguments)
}
function Assert-File {
    param([string]$Path)
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Arquivo ausente ou redirecionado.'
    }
}
function Assert-PrivateFolder {
    param([string]$Path)
    if (-not [IO.Path]::IsPathRooted($Path)) { throw 'Pasta absoluta obrigatoria.' }
    $item = Get-Item -LiteralPath $Path -Force
    if (-not $item.PSIsContainer -or $item.Parent.FullName -ne $backupRoot -or
        $item.Name -cnotmatch '^switch-jobs-cutover-[0-9]{8}_[0-9]{6}_[0-9]{3}$') { throw 'Pasta fora do escopo.' }
    for ($parent = $item; $null -ne $parent; $parent = $parent.Parent) {
        if ($parent.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Pasta redirecionada.' }
    }
    $acl = Get-Acl -LiteralPath $item.FullName
    $allowed = @($identity.User.Value, 'S-1-5-18', 'S-1-5-32-544')
    if (-not $acl.AreAccessRulesProtected -or
        $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $allowed) { throw 'Pasta sem ACL privada.' }
    foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -eq 'Allow' -and $rule.IdentityReference.Value -notin $allowed) { throw 'ACL divergente.' }
    }
    return $item.FullName
}
function Write-Context {
    $path = Join-Path $folder 'contexto.json'
    $temporary = Join-Path $folder ('contexto-' + [guid]::NewGuid().ToString('N') + '.tmp')
    $bytes = [Text.Encoding]::UTF8.GetBytes(($context | ConvertTo-Json -Compress -Depth 5))
    $stream = [IO.File]::Open($temporary, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try { $stream.Write($bytes, 0, $bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
    # Windows scanners can temporarily hold the replaced file. Never continue
    # to SQL until the exact, flushed context has been persisted successfully.
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        try {
            if (Test-Path -LiteralPath $path) { [IO.File]::Replace($temporary, $path, [NullString]::Value) }
            else { [IO.File]::Move($temporary, $path) }
            return
        } catch {
            try {
                if ([IO.File]::ReadAllText($path) -ceq [Text.Encoding]::UTF8.GetString($bytes)) { return }
            } catch {}
            if ($attempt -eq 19) { throw 'Contexto duravel nao confirmado; gravacao SQL bloqueada.' }
            Start-Sleep -Milliseconds 100
        }
    }
}
function Task-Sid {
    param($Task)
    $name = [string]$Task.Principal.UserId
    if ($name -match '^S-1-') { return $name }
    return ([Security.Principal.NTAccount]::new($name).Translate([Security.Principal.SecurityIdentifier])).Value
}
function Assert-SelectedFiles {
    Assert-File $required
    Assert-File $config
    if ([IO.File]::ReadAllText($required) -cne '{"version":1}' -or
        [IO.File]::ReadAllText($config) -cne '{"backend":"postgresql"}') { throw 'Selecao existente divergente.' }
}
function Ensure-Flag {
    param([string]$Path, [string]$Content)
    if (Test-Path -LiteralPath $Path) {
        Assert-File $Path
        if ([IO.File]::ReadAllText($Path) -cne $Content) { throw 'Flag divergente. Nao sobrescrever.' }
        return
    }
    $bytes = [Text.Encoding]::ASCII.GetBytes($Content)
    $stream = [IO.File]::Open($Path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try { $stream.Write($bytes, 0, $bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
}
function Worker-Processes {
    return @(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
        $_.CommandLine -and ($_.CommandLine -match 'services[.\\/]switch_update_v01[.\\/](worker|scheduler)' -or
                            $_.CommandLine -match 'executar_switch_update_worker[.]bat')
    })
}
function Wait-Http {
    $limit = (Get-Date).AddSeconds(90)
    while ((Get-Date) -lt $limit) {
        try {
            $response = Invoke-WebRequest 'http://127.0.0.1:5000/healthz' -UseBasicParsing -TimeoutSec 3
            if ($response.StatusCode -eq 200) { return }
        } catch {}
        Start-Sleep -Seconds 2
    }
    throw 'HTTP nao confirmado; preserve SQL selecionado.'
}

$stage = 'preflight_tarefas'
$folder = $null
$context = $null
$paused = $false
$webPaused = $false
$loadAttempted = [bool]$Retomar
$selected = $false
$lock = $null
try {
    Set-Location $root
    Assert-File $python
    $environment = Get-Content -LiteralPath (Join-Path $root 'environment.json') -Raw | ConvertFrom-Json
    $workerName = 'SentinelSwitchUpdateWorker'
    $section = $environment.PSObject.Properties['switch_update']
    if ($null -ne $section -and $null -ne $section.Value.PSObject.Properties['task_name']) {
        if ($section.Value.task_name) { $workerName = ([string]$section.Value.task_name).Trim() }
    }
    if ($workerName -cnotmatch '^[A-Za-z0-9_. -]{1,120}$') { throw 'Nome da tarefa worker invalido.' }
    $web = Get-ScheduledTask -TaskName 'AutomacaoWebStartup' -ErrorAction Stop
    $worker = Get-ScheduledTask -TaskName $workerName -ErrorAction Stop
    $webAccount = (Task-Sid $web) -eq $identity.User.Value
    $workerAccount = (Task-Sid $worker) -eq $identity.User.Value
    [ordered]@{conta_web_confere=$webAccount; conta_worker_confere=$workerAccount} | ConvertTo-Json -Compress | Write-Host
    if (-not $webAccount -or -not $workerAccount) {
        throw 'Web, worker e operador precisam da mesma conta Windows para o acesso SQL/DPAPI.'
    }
    $actions = @($worker.Actions)
    if ($actions.Count -ne 1) { throw 'Acao do worker nao confirmada.' }
    $action = [string]$actions[0].Execute + ' ' + [string]$actions[0].Arguments
    if ($action -notmatch [regex]::Escape($root) -or
        ($action -notmatch 'services[.]switch_update_v01[.]worker' -and
         $action -notmatch 'executar_switch_update_worker[.]bat')) { throw 'Acao do worker fora do projeto esperado.' }
    if ($action -match 'services[.]switch_update_v01[.]worker') {
        $workerPython = ([string]$actions[0].Execute).Trim('"')
        if ([IO.Path]::GetFileName($workerPython) -ine 'python.exe') { throw 'Interpretador do worker nao confirmado.' }
        if (-not [IO.Path]::IsPathRooted($workerPython)) { $workerPython = Join-Path $root $workerPython }
        if ([string]$actions[0].WorkingDirectory -ine $root) { throw 'Diretorio de trabalho do worker divergente.' }
        if ($action -match '--runtime-dir') {
            $runtime = [regex]::Match($action, '--runtime-dir(?:=|\s+)(?:"([^"]+)"|''([^'']+)''|([^\s]+))')
            $value = @($runtime.Groups[1].Value, $runtime.Groups[2].Value, $runtime.Groups[3].Value) |
                Where-Object { $_ } | Select-Object -First 1
            if (-not $runtime.Success -or [string]$value -ine (Join-Path $root 'data\switch_updates')) {
                throw 'Runtime do worker divergente.'
            }
        }
    } else {
        $batch = Join-Path $root 'executar_switch_update_worker.bat'
        Assert-File $batch
        $batchCode = [IO.File]::ReadAllText($batch)
        $workerPython = $null
        foreach ($candidate in [regex]::Matches($batchCode, 'if exist "%~dp0([.]?venv[0-9]*\\Scripts\\python[.]exe)"', 'IgnoreCase')) {
            $path = Join-Path $root $candidate.Groups[1].Value
            if (Test-Path -LiteralPath $path) { $workerPython = $path; break }
        }
        if (-not $workerPython) { throw 'Interpretador do batch worker nao confirmado.' }
    }
    [ordered]@{conta_web_confere=$true; conta_worker_confere=$true; acao_worker_confere=$true} |
        ConvertTo-Json -Compress | Write-Host
    if (-not $Retomar -and (-not $web.Settings.Enabled -or -not $worker.Settings.Enabled)) {
        throw 'Tarefa ja desabilitada. Conferir contexto antes do corte.'
    }
    $stage = 'preflight_python_worker'
    Assert-File $workerPython
    $null = Invoke-JsonPython $migration @('--check-database') $workerPython
    $stage = 'conferencia_sql_inicial'
    $destination = Invoke-Migration @('--check-database')
    if ($Retomar) {
        $folder = Assert-PrivateFolder $BackupDirectory
        $contextPath = Join-Path $folder 'contexto.json'
        Assert-File $contextPath
        $context = Get-Content -LiteralPath $contextPath -Raw | ConvertFrom-Json
        if ($context.version -ne 1 -or $context.source -cne $source -or
            $context.worker -cne $workerName -or $context.account_sid -cne $identity.User.Value -or
            $context.digest -cnotmatch '^[0-9a-f]{64}$' -or $context.frozen_sha256 -cnotmatch '^[0-9A-Fa-f]{64}$' -or
            $context.backup_file -cnotmatch '^sentinel-[0-9]{8}T[0-9]{12}Z[.]dump$') { throw 'Contexto incompleto ou divergente.' }
        $null = Invoke-Migration @('--check-backup', (Join-Path $automatic ($context.backup_file -replace '[.]dump$', '.json')))
        $frozen = Join-Path $folder 'historico.sqlite3'
        Assert-File $frozen
        if ((Get-FileHash -LiteralPath $frozen -Algorithm SHA256).Hash -ine $context.frozen_sha256) { throw 'Copia congelada alterada.' }
        if ($destination.autoridade_inicializada -and $destination.revisao -gt 1) {
            Assert-SelectedFiles
            $null = Invoke-Migration @('--probe-primary')
            Wait-Http
            Write-Output 'SQL ja selecionado e em uso; estado atual conferido. Nenhuma carga ou parada repetida.'
            return
        }
    } else {
        if ($destination.autoridade_inicializada -or (Test-Path -LiteralPath $required) -or (Test-Path -LiteralPath $config)) {
            throw 'Carga ou selecao ja existe. Use retomada com a pasta original.'
        }
        $stage = 'historico_fechado'
        $reviewed = Invoke-Migration @()
        if ((Read-Host 'Ensaio completo aprovado? Web e worker serao pausados. Digite ATIVAR SQL') -cne 'ATIVAR SQL') {
            throw 'Cancelado sem alteracao.'
        }
        $folder = Join-Path $backupRoot ('switch-jobs-cutover-' + (Get-Date -Format 'yyyyMMdd_HHmmss_fff'))
        New-Item -ItemType Directory -Path $folder -ErrorAction Stop | Out-Null
        $acl = [Security.AccessControl.DirectorySecurity]::new()
        $acl.SetAccessRuleProtection($true, $false)
        $acl.SetOwner($identity.User)
        foreach ($sid in @($identity.User.Value, 'S-1-5-18', 'S-1-5-32-544')) {
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
                [Security.Principal.SecurityIdentifier]::new($sid), 'FullControl',
                'ContainerInherit,ObjectInherit', 'None', 'Allow'))
        }
        Set-Acl -LiteralPath $folder -AclObject $acl
        $null = Assert-PrivateFolder $folder
        $context = [ordered]@{version=1; source=$source; worker=$workerName; account_sid=$identity.User.Value;
            digest=''; frozen_sha256=''; backup_file=''; load_attempted=$false}
        Write-Context
        $stage = 'backup_postgresql'
        $backup = Invoke-JsonPython $backupScript @('--backup')
        if (-not $backup.backup_confirmado -or $backup.arquivo -cnotmatch '^sentinel-[0-9]{8}T[0-9]{12}Z[.]dump$') {
            throw 'Backup nao confirmado.'
        }
        $context.backup_file = [string]$backup.arquivo
        Write-Context
        $null = Invoke-Migration @('--check-backup', (Join-Path $automatic ($context.backup_file -replace '[.]dump$', '.json')))
        $frozen = Join-Path $folder 'historico.sqlite3'
    }
    $stage = 'aguardando_worker'
    $paused = $true
    Disable-ScheduledTask -TaskName $workerName -ErrorAction Stop | Out-Null
    # Never Stop-ScheduledTask or Stop-Process on the worker: it may be flashing firmware.
    $limit = (Get-Date).AddSeconds(90)
    do {
        $worker = Get-ScheduledTask -TaskName $workerName -ErrorAction Stop
        $processes = @(Worker-Processes)
        if ($worker.State -ne 'Running' -and $processes.Count -eq 0) { break }
        if ((Get-Date) -ge $limit) { throw 'Worker ainda ativo; nao foi encerrado.' }
        Start-Sleep -Seconds 2
    } while ($true)
    $stage = 'parada_web'
    Disable-ScheduledTask -TaskName 'AutomacaoWebStartup' -ErrorAction Stop | Out-Null
    $webPaused = $true
    & $service -Action stop -ProjectDir $root -Port 5000
    if ($LASTEXITCODE -ne 0) { throw 'Parada web nao confirmada.' }
    $lock = [IO.File]::Open($workerLock, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::ReadWrite)
    if ($lock.Length -eq 0) { $lock.WriteByte(0); $lock.Flush($true) }
    $lock.Lock(0, 1)
    $stage = 'captura_congelada'
    if (-not $Retomar) {
        $snapshot = Invoke-Migration @('--freeze-to', $frozen)
        if ($snapshot.digest_carga -cne $reviewed.digest_carga) { throw 'Historico mudou depois da revisao. Carga nao iniciada.' }
        $context.digest = [string]$snapshot.digest_carga
        $context.frozen_sha256 = (Get-FileHash -LiteralPath $frozen -Algorithm SHA256).Hash
        Write-Context
    }
    $stage = 'preparacao_dpapi'
    $null = Invoke-Migration @('--prepare-vault', '--source', $frozen)
    $stage = 'schema_051'
    if (-not $destination.autoridade_inicializada -and -not $destination.destino_vazio) {
        $null = Invoke-Migration @('--prepare-schema')
    }
    $stage = 'conferencia_antes_da_carga'
    $destination = Invoke-Migration @('--check-database')
    if (-not $destination.autoridade_inicializada) {
        if (-not $destination.destino_vazio -or (Test-Path -LiteralPath $required) -or (Test-Path -LiteralPath $config)) {
            throw 'Inicializacao nao permitida neste estado.'
        }
        $context.load_attempted = $true
        Write-Context
        $loadAttempted = $true
        $stage = 'carga_sql'
        $loaded = Invoke-Migration @('--apply', '--source', $frozen, '--expected-digest', $context.digest)
        if (-not $loaded.commit_executado -or $loaded.modo -cne 'carga_sql_confirmada') { throw 'Commit nao confirmado.' }
    } else { $loadAttempted = $true }
    $stage = 'comparacao_integral_sql'
    $checked = Invoke-Migration @('--check-database', '--verify-source', '--source', $frozen)
    if (-not $checked.conteudo_integral_e_referencias_conferem -or $checked.revisao -ne 1 -or
        $checked.digest_carga -cne $context.digest) { throw 'SQL diferente da carga congelada.' }
    $stage = 'selecao_sql'
    Ensure-Flag $required '{"version":1}'
    Ensure-Flag $config '{"backend":"postgresql"}'
    $null = Invoke-Migration @('--probe-primary')
    $selected = $true
    $lock.Unlock(0, 1)
    $lock.Dispose()
    $lock = $null
    $stage = 'reinicio_web_worker'
    $started = (Get-Date).AddSeconds(-1)
    $previousRun = (Get-ScheduledTaskInfo -TaskName $workerName -ErrorAction Stop).LastRunTime
    Enable-ScheduledTask -TaskName $workerName -ErrorAction Stop | Out-Null
    Enable-ScheduledTask -TaskName 'AutomacaoWebStartup' -ErrorAction Stop | Out-Null
    & $service -Action start -ProjectDir $root -Port 5000
    Wait-Http
    Start-ScheduledTask -TaskName $workerName -ErrorAction Stop
    $limit = (Get-Date).AddSeconds(90)
    do {
        $info = Get-ScheduledTaskInfo -TaskName $workerName -ErrorAction Stop
        $worker = Get-ScheduledTask -TaskName $workerName -ErrorAction Stop
        if ($info.LastRunTime -ge $started -and $info.LastRunTime -gt $previousRun -and
            $worker.State -ne 'Running' -and @(Worker-Processes).Count -eq 0) {
            if ($info.LastTaskResult -eq 267009) { Start-Sleep -Seconds 2; continue }
            if ($info.LastTaskResult -ne 0) { throw 'Tarefa worker retornou falha; preserve SQL selecionado.' }
            break
        }
        if ((Get-Date) -ge $limit) { throw 'Resultado do worker ainda nao confirmado; ele nao foi encerrado.' }
        Start-Sleep -Seconds 2
    } while ($true)
    $stage = 'conferencia_final'
    $null = Invoke-Migration @('--probe-primary')
    Write-Output 'Agendamentos e historico em PostgreSQL exclusivo; HTTP 200; tarefa worker concluida com resultado 0.'
    Write-Output ('Backup e preparacao: ' + $folder)
    Write-Output 'Credenciais tecnicas em DPAPI; arquivos SQLite, logs e firmware preservados. Confira o historico no navegador.'
} catch {
    Write-Output ('Ativacao interrompida na etapa: ' + $stage)
    if ($folder) { Write-Output ('Preparacao para retomada: ' + $folder) }
    if ($paused -and -not $loadAttempted) {
        try {
            if ($lock) { $lock.Dispose(); $lock = $null }
            Enable-ScheduledTask -TaskName $workerName -ErrorAction Stop | Out-Null
            if ($webPaused) {
                Enable-ScheduledTask -TaskName 'AutomacaoWebStartup' -ErrorAction Stop | Out-Null
                & $service -Action start -ProjectDir $root -Port 5000
            }
            Write-Output 'Nenhuma carga tentada; tarefas anteriores reabilitadas.'
        } catch { Write-Output 'Reinicio anterior a carga nao confirmado.' }
    } elseif ($loadAttempted -and -not $selected) {
        Write-Output 'Carga pode existir. Nao reativar escritores ou repetir sem conferencia SQL; confira o estado das tarefas.'
    } else { Write-Output 'Preserve a selecao existente. Nenhum retorno automatico ao SQLite.' }
    throw 'Envie somente etapa e retorno sanitizado. Nao repetir carga automaticamente.'
} finally {
    if ($lock) { $lock.Dispose() }
}
