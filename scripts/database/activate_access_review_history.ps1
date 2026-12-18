[CmdletBinding()]
param([switch]$SomentePlano, [switch]$Retomar, [string]$BackupDirectory)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($SomentePlano) {
    Write-Output 'Confere conta web/PAD, Python e historico fechado; confirma pausa externa e backup PostgreSQL.'
    Write-Output 'Desabilita tarefas locais reconhecidas e web, sem matar revisoes; adquire locks de admissao/execucao/fila.'
    Write-Output 'Congela as duas bases, aplica 052, carrega uma vez, compara todos os payloads e seleciona SQL.'
    Write-Output 'Retoma web/tarefas anteriores; confere HTTP e SQL. Retomar consulta SQL antes de qualquer carga.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or ($env:SENTINEL_RUNTIME_MODE -and $env:SENTINEL_RUNTIME_MODE -ne 'production')) {
    throw 'Execute somente no Rigel de producao.'
}
$root = 'C:\Automacao'
$backupRoot = 'E:\Sentinel\PostgreSQL\backups'
$automatic = Join-Path $backupRoot 'automatico'
$python = Join-Path $root '.venv31410\Scripts\python.exe'
$migration = Join-Path $root 'scripts\database\migrate_access_review_history.py'
$backupScript = Join-Path $root 'scripts\database\postgresql_backup.py'
$service = Join-Path $root 'servico_web.ps1'
$sourceRoot = Join-Path $root 'instance\access_review'
$required = Join-Path $root 'instance\access-review-sql-only.json'
$config = Join-Path $root 'instance\access-review-storage.json'
$pattern = 'services[.\\/]access_review_v1[.\\/](run_automate|run_monthly|watchdog|front_test|integrated_test)'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([Security.Principal.WindowsPrincipal]::new($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Abra PowerShell elevado na conta Windows ja conferida para web/PAD.'
}

function Invoke-JsonPython {
    param([string]$Script, [string[]]$Arguments)
    $lines = @(& $python -B -X utf8 $Script @Arguments)
    $status = $LASTEXITCODE
    $lines | Write-Host
    if ($status -ne 0) { throw 'Operacao nao confirmada; preserve o retorno sanitizado.' }
    return (($lines -join "`n") | ConvertFrom-Json)
}
function Invoke-Migration {
    param([string[]]$Arguments)
    return (Invoke-JsonPython $migration $Arguments)
}
function Assert-File {
    param([string]$Path)
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Arquivo ausente ou redirecionado.' }
}
function Assert-Directory {
    param([string]$Path)
    $item = Get-Item -LiteralPath $Path -Force
    if (-not $item.PSIsContainer) { throw 'Pasta obrigatoria ausente.' }
    for ($parent=$item; $null -ne $parent; $parent=$parent.Parent) {
        if ($parent.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Pasta redirecionada.' }
    }
}
function Assert-PrivateFolder {
    param([string]$Path)
    if (-not [IO.Path]::IsPathRooted($Path)) { throw 'Pasta absoluta obrigatoria.' }
    $item = Get-Item -LiteralPath $Path -Force
    if (-not $item.PSIsContainer -or $item.Parent.FullName -ne $backupRoot -or
        $item.Name -cnotmatch '^access-review-cutover-[0-9]{8}_[0-9]{6}_[0-9]{3}$') { throw 'Pasta fora do escopo.' }
    for ($parent=$item; $null -ne $parent; $parent=$parent.Parent) {
        if ($parent.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Pasta redirecionada.' }
    }
    $acl = Get-Acl -LiteralPath $item.FullName
    $allowed = @($identity.User.Value, 'S-1-5-18', 'S-1-5-32-544')
    if (-not $acl.AreAccessRulesProtected -or $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $allowed) {
        throw 'Pasta sem ACL privada.'
    }
    foreach ($rule in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -eq 'Allow' -and $rule.IdentityReference.Value -notin $allowed) { throw 'ACL divergente.' }
    }
    return $item.FullName
}
function Write-Context {
    $path = Join-Path $folder 'contexto.json'
    $temporary = Join-Path $folder ('contexto-' + [guid]::NewGuid().ToString('N') + '.tmp')
    $bytes = [Text.Encoding]::UTF8.GetBytes(($context | ConvertTo-Json -Depth 6 -Compress))
    $stream = [IO.File]::Open($temporary,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try { $stream.Write($bytes,0,$bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
    for ($attempt=0; $attempt -lt 20; $attempt++) {
        try {
            if (Test-Path -LiteralPath $path) { [IO.File]::Replace($temporary,$path,[NullString]::Value) }
            else { [IO.File]::Move($temporary,$path) }
            return
        } catch {
            try {
                if ([IO.File]::ReadAllText($path) -ceq [Text.Encoding]::UTF8.GetString($bytes)) { return }
            } catch {}
            if ($attempt -eq 19) { throw 'Contexto duravel nao confirmado; carga SQL bloqueada.' }
            Start-Sleep -Milliseconds 100
        }
    }
}
function Task-Sid {
    param($Task)
    $account = [string]$Task.Principal.UserId
    if ($account -match '^S-1-') { return $account }
    return ([Security.Principal.NTAccount]::new($account).Translate([Security.Principal.SecurityIdentifier])).Value
}
function Review-Tasks {
    foreach ($task in @(Get-ScheduledTask -ErrorAction Stop)) {
        if (@($task.Actions | Where-Object {
            $_.PSObject.Properties['Execute'] -and ($_.Execute+' '+$_.Arguments) -match $pattern
        }).Count) { $task }
    }
}
function Review-Processes {
    return @(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object { $_.CommandLine -and $_.CommandLine -match $pattern })
}
function Ensure-Flag {
    param([string]$Path,[string]$Content)
    if (Test-Path -LiteralPath $Path) {
        Assert-File $Path
        if ([IO.File]::ReadAllText($Path) -cne $Content) { throw 'Selecao existente divergente.' }
        return
    }
    $temporary = $Path+'.preparing-'+[guid]::NewGuid().ToString('N')
    $bytes = [Text.Encoding]::ASCII.GetBytes($Content)
    $stream = [IO.File]::Open($temporary,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try { $stream.Write($bytes,0,$bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
    [IO.File]::Move($temporary,$Path)
}
function Release-Locks {
    foreach ($handle in $locks) { $handle.Dispose() }
    $locks.Clear()
}
function Restore-Tasks {
    foreach ($record in @($context.tasks)) {
        if ($record.enabled) { Enable-ScheduledTask -TaskName $record.name -TaskPath $record.path -ErrorAction Stop | Out-Null }
    }
    if ($context.web_enabled) {
        Enable-ScheduledTask -TaskName 'AutomacaoWebStartup' -ErrorAction Stop | Out-Null
        & $service -Action start -ProjectDir $root -Port 5000
    }
}
function Wait-Http {
    $limit = (Get-Date).AddSeconds(90)
    do {
        try {
            if ((Invoke-WebRequest 'http://127.0.0.1:5000/healthz' -UseBasicParsing -TimeoutSec 3).StatusCode -eq 200) { return }
        } catch {}
        if ((Get-Date) -ge $limit) { throw 'HTTP nao confirmado; preserve a selecao SQL.' }
        Start-Sleep -Seconds 2
    } while ($true)
}

$stage = 'preflight'
$folder = $null
$context = $null
$paused = $false
$loadAttempted = [bool]$Retomar
$selected = $false
$locks = [Collections.Generic.List[IO.FileStream]]::new()
try {
    Set-Location $root
    foreach ($path in @($root,$backupRoot,$automatic,$sourceRoot,(Join-Path $root 'instance'))) { Assert-Directory $path }
    foreach ($path in @($python,$migration,$backupScript,$service)) { Assert-File $path }
    $web = Get-ScheduledTask -TaskName 'AutomacaoWebStartup' -ErrorAction Stop
    if ((Task-Sid $web) -cne $identity.User.Value) { throw 'Conta atual diferente da web/PAD conferida.' }
    $localTasks = @(Review-Tasks)
    foreach ($task in $localTasks) {
        if ((Task-Sid $task) -cne $identity.User.Value) { throw 'Tarefa local usa conta ainda nao validada para SQL.' }
    }
    if (@(Review-Processes).Count -gt 0) { throw 'Revisao/supervisor ainda ativo; nenhum processo foi encerrado.' }
    $destination = Invoke-Migration @('--check-database')
    if ($Retomar) {
        $folder = Assert-PrivateFolder $BackupDirectory
        $contextPath = Join-Path $folder 'contexto.json'
        Assert-File $contextPath
        $context = Get-Content -LiteralPath $contextPath -Raw | ConvertFrom-Json
        if ($context.version -ne 1 -or $context.source -cne $sourceRoot -or
            $context.account_sid -cne $identity.User.Value -or $context.digest -cnotmatch '^[0-9a-f]{64}$' -or
            $context.queue_sha256 -cnotmatch '^[0-9A-Fa-f]{64}$' -or $context.executions_sha256 -cnotmatch '^[0-9A-Fa-f]{64}$' -or
            $context.backup_file -cnotmatch '^sentinel-[0-9]{8}T[0-9]{12}Z[.]dump$') { throw 'Contexto incompleto ou divergente.' }
        foreach ($record in @($context.tasks)) {
            if (-not @($localTasks | Where-Object { $_.TaskName -ceq $record.name -and $_.TaskPath -ceq $record.path }).Count) {
                throw 'Tarefa do contexto nao confere com inventario atual.'
            }
        }
        foreach ($entry in @(@('queue.sqlite3',$context.queue_sha256),@('executions.sqlite3',$context.executions_sha256))) {
            $path = Join-Path $folder $entry[0]
            Assert-File $path
            if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ine $entry[1]) { throw 'Copia congelada divergente.' }
        }
        $manifest = Join-Path $automatic ($context.backup_file -replace '[.]dump$','.json')
        $null = Invoke-Migration @('--check-backup',$manifest)
        if ($destination.autoridade_inicializada -and (Test-Path -LiteralPath $required) -and (Test-Path -LiteralPath $config)) {
            $null = Invoke-Migration @('--probe-primary')
            $selected = $true
            Restore-Tasks
            Wait-Http
            Write-Output 'SQL ja selecionado e validado. Web conferida; nenhuma carga ou copia repetida.'
            return
        }
    } else {
        if (-not $web.Settings.Enabled -or $destination.autoridade_inicializada -or
            (Test-Path -LiteralPath $required) -or (Test-Path -LiteralPath $config)) { throw 'Estado existente exige conferencia/retomada.' }
        $reviewed = Invoke-Migration @()
        if ((Read-Host 'Pausou recorrencias cloud/PAD e confirmou conta/Python? Digite ATIVAR SQL') -cne 'ATIVAR SQL') {
            throw 'Cancelado antes de qualquer alteracao.'
        }
        $folder = Join-Path $backupRoot ('access-review-cutover-'+(Get-Date -Format 'yyyyMMdd_HHmmss_fff'))
        New-Item -ItemType Directory -Path $folder -ErrorAction Stop | Out-Null
        $acl = [Security.AccessControl.DirectorySecurity]::new()
        $acl.SetAccessRuleProtection($true,$false)
        $acl.SetOwner($identity.User)
        foreach ($sid in @($identity.User.Value,'S-1-5-18','S-1-5-32-544')) {
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
                [Security.Principal.SecurityIdentifier]::new($sid),'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
        }
        Set-Acl -LiteralPath $folder -AclObject $acl
        $null = Assert-PrivateFolder $folder
        $records = @($localTasks | ForEach-Object { [ordered]@{name=$_.TaskName;path=$_.TaskPath;enabled=[bool]$_.Settings.Enabled} })
        $context = [ordered]@{version=1; source=$sourceRoot; account_sid=$identity.User.Value;
            web_enabled=[bool]$web.Settings.Enabled; tasks=$records; digest=''; queue_sha256=''; executions_sha256='';
            backup_file=''; load_attempted=$false}
        Write-Context
        $stage = 'backup_postgresql'
        $backup = Invoke-JsonPython $backupScript @('--backup')
        if (-not $backup.backup_confirmado -or $backup.arquivo -cnotmatch '^sentinel-[0-9]{8}T[0-9]{12}Z[.]dump$') { throw 'Backup nao confirmado.' }
        $context.backup_file = [string]$backup.arquivo
        Write-Context
        $manifest = Join-Path $automatic ($context.backup_file -replace '[.]dump$','.json')
        $null = Invoke-Migration @('--check-backup',$manifest)
    }
    $stage = 'pausa_tarefas_e_web'
    $paused = $true
    foreach ($record in @($context.tasks)) { Disable-ScheduledTask -TaskName $record.name -TaskPath $record.path -ErrorAction Stop | Out-Null }
    if (@(Review-Processes).Count -gt 0) { throw 'Revisao iniciada durante preflight; nenhum processo foi encerrado.' }
    Disable-ScheduledTask -TaskName 'AutomacaoWebStartup' -ErrorAction Stop | Out-Null
    & $service -Action stop -ProjectDir $root -Port 5000
    if ($LASTEXITCODE -ne 0) { throw 'Parada web nao confirmada.' }
    $stage = 'locks_da_revisao'
    foreach ($relative in @('runtime\admission.lock','execution.lock','queue.worker.lock')) {
        $path = Join-Path $sourceRoot $relative
        $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path))
        Assert-Directory ([IO.Path]::GetDirectoryName($path))
        $handle = [IO.File]::Open($path,[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::ReadWrite)
        $locks.Add($handle)
        if ($handle.Length -eq 0) { $handle.WriteByte(0); $handle.Flush($true) }
        $handle.Lock(0,1)
    }
    if (-not $Retomar) {
        $stage = 'copia_congelada'
        $snapshot = Invoke-Migration @('--freeze-to',$folder,'--external-writers-paused')
        if ($snapshot.digest_carga -cne $reviewed.digest_carga) { throw 'Historico mudou depois da conferencia inicial.' }
        $context.digest = [string]$snapshot.digest_carga
        $context.queue_sha256 = (Get-FileHash -LiteralPath (Join-Path $folder 'queue.sqlite3') -Algorithm SHA256).Hash
        $context.executions_sha256 = (Get-FileHash -LiteralPath (Join-Path $folder 'executions.sqlite3') -Algorithm SHA256).Hash
        Write-Context
    }
    $stage = 'schema_052'
    if (-not $destination.autoridade_inicializada -and $destination.schema_sql -eq 'ausente') {
        $null = Invoke-Migration @('--prepare-schema','--external-writers-paused','--backup-manifest',$manifest)
    }
    $stage = 'conferencia_antes_carga'
    $destination = Invoke-Migration @('--check-database')
    if (-not $destination.autoridade_inicializada) {
        if (-not $destination.destino_vazio -or (Test-Path -LiteralPath $required) -or (Test-Path -LiteralPath $config)) {
            throw 'Inicializacao nao permitida neste estado.'
        }
        $context.load_attempted = $true
        Write-Context
        $loadAttempted = $true
        $stage = 'carga_sql'
        $loaded = Invoke-Migration @('--apply','--source',$folder,'--expected-digest',$context.digest,
            '--external-writers-paused','--backup-manifest',$manifest)
        if (-not $loaded.commit_executado) { throw 'Carga nao confirmada.' }
    } else { $loadAttempted = $true }
    $stage = 'comparacao_integral_sql'
    $checked = Invoke-Migration @('--check-database','--verify-source','--source',$folder,'--external-writers-paused')
    if (-not $checked.conteudo_integral_confere_com_copia_congelada -or $checked.digest_carga -cne $context.digest) {
        throw 'SQL diferente da copia congelada.'
    }
    $stage = 'selecao_sql'
    Ensure-Flag $required '{"version":1}'
    Ensure-Flag $config '{"backend":"postgresql"}'
    $null = Invoke-Migration @('--probe-primary')
    $selected = $true
    Release-Locks
    $stage = 'reinicio_web'
    Restore-Tasks
    Wait-Http
    $null = Invoke-Migration @('--probe-primary')
    Write-Output 'Fila e historico da Revisao de Acessos em PostgreSQL exclusivo; HTTP 200 confirmado.'
    Write-Output ('Backup e preparacao: '+$folder)
    Write-Output 'Bases SQLite e documentos preservados. Confira fila/historico/sino; depois retome as recorrencias externas.'
} catch {
    Write-Output ('Ativacao interrompida na etapa: '+$stage)
    if ($folder) { Write-Output ('Preparacao para retomada: '+$folder) }
    Release-Locks
    if ($paused -and -not $loadAttempted) {
        try { Restore-Tasks; Write-Output 'Nenhuma carga tentada; tarefas anteriores reabilitadas.' }
        catch { Write-Output 'Reinicio anterior a carga nao confirmado.' }
    } elseif ($loadAttempted -and -not $selected) {
        Write-Output 'Carga pode existir. Preserve tarefas pausadas e confira SQL antes de qualquer repeticao.'
    } else { Write-Output 'Preserve o backend selecionado. Nao restaurar SQLite automaticamente.' }
    throw 'Envie somente etapa e retorno sanitizado. Nao repetir carga automaticamente.'
} finally { Release-Locks }
