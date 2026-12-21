[CmdletBinding()]
param(
    [switch]$SomentePlano,
    [switch]$Retomar,
    [string]$ExpectedDigest,
    [string]$EnsaioDirectory,
    [string]$BackupDirectory
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($SomentePlano) {
    Write-Output 'Exige ensaio isolado aprovado, digest revisado e outros escritores pausados.'
    Write-Output 'Backup novo restrito; para web; congela observacoes; 050; carga e conferencia SQL.'
    Write-Output 'Seleciona SQL exclusivo do snapshot firmware; preserva SQLite dos jobs sem fallback de inventario; inicia web e confere HTTP.'
    Write-Output 'Retomar: confere SQL antes de gravar; carga existente nunca e repetida.'
    Write-Output 'Nunca voltar automaticamente ao SQLite depois de uma tentativa de carga.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or
    ($env:SENTINEL_RUNTIME_MODE -and $env:SENTINEL_RUNTIME_MODE -ne 'production')) {
    throw 'Execute somente no Rigel de producao.'
}
if ($ExpectedDigest -cnotmatch '^[0-9a-f]{64}$') { throw 'Informe o digest exato da simulacao revisada.' }
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Abra PowerShell como administrador, na mesma conta Windows da tarefa web.'
}
$task = Get-ScheduledTask -TaskName 'AutomacaoWebStartup'
$taskSid = if ($task.Principal.UserId -match '^S-1-') {
    [Security.Principal.SecurityIdentifier]::new($task.Principal.UserId)
} else {
    [Security.Principal.NTAccount]::new($task.Principal.UserId).Translate(
        [Security.Principal.SecurityIdentifier])
}
if ($identity.User.Value -ne $taskSid.Value -or (-not $Retomar -and -not $task.Settings.Enabled)) {
    throw 'Conta ou estado da tarefa divergente. Nao iniciar ativacao.'
}

$root = 'C:\Automacao'
$backupRoot = 'E:\Sentinel\PostgreSQL\backups'
$bin = 'C:\Program Files\PostgreSQL\18\bin'
$python = Join-Path $root '.venv31410\Scripts\python.exe'
$migration = Join-Path $root 'scripts\database\migrate_switch_firmware_inventory.py'
$ddl = Join-Path $root 'scripts\database\sql\050_switch_firmware_inventory_repository.sql'
$service = Join-Path $root 'servico_web.ps1'
$source = $null
$instance = Join-Path $root 'instance'
$config = Join-Path $instance 'switch-firmware-inventory-storage.json'
$required = Join-Path $instance 'switch-firmware-inventory-sql-only.json'

function Assert-File {
    param([string]$Path)
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Arquivo ausente ou redirecionado.'
    }
}
function Assert-PrivateFolder {
    param([string]$Path, [string]$NamePattern)
    if (-not [IO.Path]::IsPathRooted($Path)) { throw 'Pasta absoluta obrigatoria.' }
    $item = Get-Item -LiteralPath $Path -Force
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $item.Parent.FullName -ne $backupRoot -or $item.Name -cnotmatch $NamePattern) {
        throw 'Pasta de preparacao fora do destino esperado.'
    }
    $acl = Get-Acl -LiteralPath $item.FullName
    if (-not $acl.AreAccessRulesProtected) { throw 'ACL da pasta nao e restrita.' }
    $allowed = @($identity.User.Value, 'S-1-5-18', 'S-1-5-32-544')
    foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -eq 'Allow' -and $rule.IdentityReference.Value -notin $allowed) {
            throw 'ACL permite outra identidade. Nao utilizar pasta.'
        }
    }
    return $item.FullName
}
function Invoke-Pg {
    param([string]$Tool, [string[]]$Arguments)
    & (Join-Path $bin $Tool) @Arguments
    if ($LASTEXITCODE -ne 0) { throw ('Etapa PostgreSQL falhou: ' + $Tool) }
}
function Invoke-Migration {
    param([string[]]$Arguments)
    $output = & $python -B -X utf8 $migration @Arguments
    $status = $LASTEXITCODE
    $output | Write-Host
    if ($status -ne 0) { throw 'Operacao de observacoes de firmware nao confirmada.' }
    return (($output -join "`n") | ConvertFrom-Json)
}
function Ensure-Flag {
    param([string]$Path, [string]$Content)
    if (-not [IO.Path]::IsPathRooted($Path)) { throw 'Flag precisa de caminho absoluto.' }
    if (Test-Path -LiteralPath $Path) {
        Assert-File $Path
        if (-not $Retomar -or [IO.File]::ReadAllText($Path) -cne $Content) {
            throw 'Flag existente divergente. Nao sobrescrever.'
        }
        return
    }
    $bytes = [Text.Encoding]::ASCII.GetBytes($Content)
    $stream = [IO.File]::Open($Path, [IO.FileMode]::CreateNew,
        [IO.FileAccess]::Write, [IO.FileShare]::None)
    try { $stream.Write($bytes, 0, $bytes.Length); $stream.Flush($true) }
    finally { $stream.Dispose() }
}

function Assert-SourcePath {
    param([string]$Path)
    if (-not [IO.Path]::IsPathRooted($Path)) { throw 'Origem absoluta obrigatoria.' }
    $full = [IO.Path]::GetFullPath($Path)
    if (-not $full.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Origem fora do projeto. Corte automatico nao permitido.'
    }
    $parent = [IO.Path]::GetDirectoryName($full)
    while ($parent -and $parent -ne $root) {
        $item = Get-Item -LiteralPath $parent -Force
        if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Pasta de origem redirecionada.'
        }
        $parent = [IO.Path]::GetDirectoryName($parent)
    }
    return $full
}

foreach ($path in @($python, $migration, $ddl, $service) + @(
    'pg_dump.exe', 'pg_restore.exe', 'psql.exe' | ForEach-Object { Join-Path $bin $_ })) { Assert-File $path }
foreach ($path in @($root, $instance, (Join-Path $root 'data'),
                    'E:\Sentinel', 'E:\Sentinel\PostgreSQL', $backupRoot)) {
    $item = Get-Item -LiteralPath $path -Force
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Diretorio ausente ou redirecionado.'
    }
}
if (-not $Retomar -and ((Test-Path -LiteralPath $config) -or (Test-Path -LiteralPath $required))) {
    throw 'Flags ja existem. Nao repetir ativacao.'
}
Set-Location -LiteralPath $root
$confirmation = if ($Retomar) { 'RETOMAR SQL' } else { 'ATIVAR SQL' }
if ((Read-Host ('Ensaio aprovado e outros escritores pausados? Digite ' + $confirmation)) -cne $confirmation) {
    throw 'Cancelado. Nenhuma alteracao executada.'
}

$stage = 'preparacao'
$folder = $null
$loadAttempted = [bool]$Retomar
$taskDisabled = $false
$sqlSelected = $false
try {
    $stage = 'origem_configurada'
    $resolver = @'
from scripts.database.audit_switch_firmware_inventory_source import DATABASE_PATH as SOURCE_PATH
try:
    print(str(SOURCE_PATH.resolve()))
except Exception:
    raise SystemExit(1)
'@
    $resolved = @($resolver | & $python -B -X utf8 -)
    if ($LASTEXITCODE -ne 0 -or $resolved.Count -ne 1) { throw 'Origem nao confirmada.' }
    $source = Assert-SourcePath ([string]$resolved[0])
    if ($Retomar) {
        $folder = Assert-PrivateFolder $BackupDirectory '^switch-firmware-inventory-cutover-[0-9]{8}_[0-9]{6}_[0-9]{3}$'
        $contextFile = Join-Path $folder 'contexto.json'
        Assert-File $contextFile
        $context = [IO.File]::ReadAllText($contextFile) | ConvertFrom-Json
        if ($context.version -ne 1 -or $context.source -cne $source -or
            $context.ensaio_digest -cne $ExpectedDigest -or
            $context.digest -cnotmatch '^[0-9a-f]{64}$' -or
            $context.source_sha256 -cnotmatch '^[0-9A-Fa-f]{64}$') { throw 'Contexto da retomada divergente.' }
    } else {
        $rehearsal = Assert-PrivateFolder $EnsaioDirectory '^switch-firmware-rehearsal-[0-9]{8}_[0-9]{6}_[0-9]{3}$'
        $previousDump = Join-Path $rehearsal 'sentinel.dump'
        $previousSource = Join-Path $rehearsal 'inventario-firmware.json'
        Assert-File $previousDump
        Assert-File $previousSource
        $reviewed = Invoke-Migration @('--source', $previousSource)
        if ($reviewed.digest_carga -cne $ExpectedDigest) {
            throw 'Fonte diferente do ensaio revisado. Nao ativar.'
        }
        $stage = 'preflight_sql'
        $sql = @'
BEGIN TRANSACTION READ ONLY;
DO $$
BEGIN
    IF current_database() <> 'sentinel' OR current_user <> 'sentinel_admin'
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'), chr(92), '/') <> 'E:/Sentinel/PostgreSQL/data'
       OR to_regclass('operacional.switch_firmware_inventory_runtime') IS NOT NULL
       OR NOT pg_has_role(current_user, 'sentinel_owner', 'MEMBER')
       OR to_regclass('operacional.sincronizacoes_firmware_switches') IS NULL
    THEN RAISE EXCEPTION 'Contexto inesperado. Nao repetir ativacao.';
    END IF;
END $$;
COMMIT;
'@
        $sql | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 `
            -U sentinel_admin -d sentinel -W -v ON_ERROR_STOP=1 -f -
        if ($LASTEXITCODE -ne 0) { throw 'Preflight SQL nao confirmado.' }
        $folder = Join-Path $backupRoot ('switch-firmware-inventory-cutover-' + (Get-Date -Format 'yyyyMMdd_HHmmss_fff'))
        New-Item -ItemType Directory -Path $folder -ErrorAction Stop | Out-Null
        $acl = [Security.AccessControl.DirectorySecurity]::new()
        $acl.SetAccessRuleProtection($true, $false)
        foreach ($sid in @($identity.User.Value, 'S-1-5-18', 'S-1-5-32-544') | Select-Object -Unique) {
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
                [Security.Principal.SecurityIdentifier]::new($sid), 'FullControl',
                'ContainerInherit,ObjectInherit', 'None', 'Allow'))
        }
        Set-Acl -LiteralPath $folder -AclObject $acl
        $context = @{ version = 1; source = $source; ensaio_digest = $ExpectedDigest } | ConvertTo-Json -Compress
        [IO.File]::WriteAllText((Join-Path $folder 'contexto.json'), $context, [Text.Encoding]::UTF8)
        $stage = 'backup_atual'
        Invoke-Pg 'pg_dump.exe' @('-h', '127.0.0.1', '-p', '5433', '-U', 'sentinel_admin',
            '-W', '-Fc', '--file', (Join-Path $folder 'sentinel.dump'), 'sentinel')
    }
    $frozen = Join-Path $folder 'inventario-firmware-antes-corte.json'
    $dump = Join-Path $folder 'sentinel.dump'
    Assert-File $dump
    if ((Get-Item -LiteralPath $dump).Length -le 0) { throw 'Backup vazio.' }
    $stage = 'conferencia_atualizacoes_em_execucao'
    $idleProbe = @'
import sys
from scripts.database.migrate_switch_firmware_inventory import require_idle_updates
from scripts.database.audit_switch_firmware_inventory_source import DATABASE_PATH
try:
    require_idle_updates(DATABASE_PATH)
    print('{"jobs_em_execucao": false}')
except Exception:
    print('{"parada_para_corte_autorizada": false}')
    sys.exit(1)
'@
    $idleProbe | & $python -B -X utf8 -
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao em execucao ou estado nao confirmado. Web preservada.' }
    $stage = 'parada_web'
    Disable-ScheduledTask -TaskName 'AutomacaoWebStartup' -ErrorAction Stop | Out-Null
    $taskDisabled = $true
    & $service -Action stop -ProjectDir $root -Port 5000
    $stopProbe = @'
import sys
from scripts.database.migrate_vm_runtime import require_stopped_web
try:
    require_stopped_web()
    print('{"parada_web_confirmada": true}')
except Exception:
    print('{"parada_web_confirmada": false}')
    sys.exit(1)
'@
    $stopProbe | & $python -B -X utf8 -
    if ($LASTEXITCODE -ne 0) { throw 'Parada web nao confirmada.' }
    $stage = 'origem_congelada'
    if (-not $Retomar) {
        Assert-File $source
        $null = Invoke-Migration @('--freeze-to', $frozen)
    }
    foreach ($file in @($frozen, $dump)) {
        Assert-File $file
        if ((Get-Item -LiteralPath $file).Length -le 0) { throw 'Copia de preparacao vazia.' }
    }
    & (Join-Path $bin 'pg_restore.exe') --list $dump | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Catalogo do backup ilegivel.' }
    $snapshot = Invoke-Migration @('--source', $frozen)
    $loadDigest = [string]$snapshot.digest_carga
    $sourceHash = (Get-FileHash -LiteralPath $frozen -Algorithm SHA256).Hash
    if ($Retomar) {
        if ($context.digest -cne $loadDigest -or $context.source_sha256 -ine $sourceHash) {
            throw 'Copia diferente da captura aprovada no corte.'
        }
    } else {
        $snapshot | ConvertTo-Json -Depth 10 | Write-Output
        if ((Read-Host 'Confira a captura atual. Digite CONFIRMAR CARGA') -cne 'CONFIRMAR CARGA') {
            throw 'Carga cancelada.'
        }
        $context = @{version=1; source=$source; ensaio_digest=$ExpectedDigest;
                     digest=$loadDigest; source_sha256=$sourceHash} | ConvertTo-Json -Compress
        [IO.File]::WriteAllText((Join-Path $folder 'contexto.json'), $context, [Text.Encoding]::UTF8)
    }
    $stage = 'conferencia_schema'
    $schemaProbe = @'
BEGIN TRANSACTION READ ONLY;
DO $$
BEGIN
    IF current_database() <> 'sentinel' OR current_user <> 'sentinel_admin'
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'), chr(92), '/') <> 'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Contexto inesperado.';
    END IF;
END $$;
SELECT CASE WHEN to_regclass('operacional.switch_firmware_inventory_runtime') IS NULL THEN 'ausente' ELSE 'presente' END;
COMMIT;
'@
    $schema = @($schemaProbe | & (Join-Path $bin 'psql.exe') -X -q -t -A -h 127.0.0.1 -p 5433 `
        -U sentinel_admin -d sentinel -W -v ON_ERROR_STOP=1 -f -)
    if ($LASTEXITCODE -ne 0 -or $schema.Count -ne 1 -or $schema[0] -notin @('ausente', 'presente')) {
        throw 'Schema nao confirmado.'
    }
    if ($schema[0] -eq 'ausente') {
        $stage = 'ddl_050'
        Invoke-Pg 'psql.exe' @('-X', '-q', '-h', '127.0.0.1', '-p', '5433', '-U',
            'sentinel_admin', '-d', 'sentinel', '-W', '-v', 'ON_ERROR_STOP=1', '-f', $ddl)
    }

    Assert-File $source
    $null = Invoke-Migration @('--check-source', '--source', $frozen)

    $stage = 'conferencia_destino'
    $destination = Invoke-Migration @('--check-database')
    if (-not $destination.autoridade_inicializada) {
        if (-not $destination.destino_vazio -or -not (Test-Path -LiteralPath $source) -or
            (Test-Path -LiteralPath $required) -or (Test-Path -LiteralPath $config)) {
            throw 'Inicializacao SQL nao permitida neste estado.'
        }
        $stage = 'carga_sql'
        $loadAttempted = $true
        $loaded = Invoke-Migration @('--apply', '--source', $frozen, '--expected-digest', $loadDigest,
            '--writers-stopped', '--runtime-account-confirmed')
        if ($loaded.modo -ne 'carga_sql_confirmada' -or -not $loaded.commit_executado) {
            throw 'Commit nao confirmado.'
        }
    } else { $loadAttempted = $true }
    $stage = 'conferencia_sql'
    $alreadySelected = $false
    if ($Retomar -and (Test-Path -LiteralPath $required) -and (Test-Path -LiteralPath $config)) {
        Assert-File $required
        Assert-File $config
        if ([IO.File]::ReadAllText($required) -cne '{"version":1}' -or
            [IO.File]::ReadAllText($config) -cne '{"backend":"postgresql"}') {
            throw 'Flags existentes divergentes. Nao sobrescrever.'
        }
        $alreadySelected = $true
    }
    if ($alreadySelected -and $destination.autoridade_inicializada -and $destination.revisao -gt 1) {
        if (-not $destination.relatorio_sql_validado) {
            throw 'Estado SQL atual nao confirmado.'
        }
        # The selected primary has already accepted newer collections. Never
        # replace it with the old frozen bootstrap document or repeat its load.
        $checked = Invoke-Migration @('--check-database')
        if (-not $checked.autoridade_inicializada -or $checked.revisao -lt $destination.revisao -or
            -not $checked.relatorio_sql_validado) {
            throw 'Conferencia da autoridade atual nao confirmada.'
        }
        Write-Output 'SQL ja selecionado com publicacao posterior; estado atual conferido sem repetir carga.'
    } else {
        $checked = Invoke-Migration @('--check-database', '--verify-source', '--source', $frozen)
        if ($checked.revisao -ne 1 -or $checked.digest_carga -cne $loadDigest -or
            -not $checked.conteudo_integral_confere_com_origem -or
            -not $checked.relatorio_sql_validado) { throw 'Conteudo SQL divergente.' }
        $null = Invoke-Migration @('--check-source', '--source', $frozen)
    }

    $stage = 'selecao_backend'
    Ensure-Flag $required '{"version":1}'
    Ensure-Flag $config '{"backend":"postgresql"}'
    $backendProbe = @'
import sys
from services.switch_firmware_inventory_storage import enabled, read
try:
    if not enabled():
        raise RuntimeError()
    snapshot = read()
    if snapshot.revision < 1:
        raise RuntimeError()
    print('{"backend_inventario_firmware": "postgresql_exclusivo", "fallback_sqlite": false, "leitura_primaria_confirmada": true}')
except Exception:
    print('{"selecao_sql_confirmada": false}')
    sys.exit(1)
'@
    $backendProbe | & $python -B -X utf8 -
    if ($LASTEXITCODE -ne 0) { throw 'Selecao SQL nao confirmada.' }
    $sqlSelected = $true
    $stage = 'reinicio_sql'
    Enable-ScheduledTask -TaskName 'AutomacaoWebStartup' -ErrorAction Stop | Out-Null
    $taskDisabled = $false
    & $service -Action start -ProjectDir $root -Port 5000
    $healthy = $false
    $limit = (Get-Date).AddSeconds(120)
    while ((Get-Date) -lt $limit) {
        try {
            $response = Invoke-WebRequest 'http://127.0.0.1:5000/healthz' -UseBasicParsing -TimeoutSec 3
            if ($response.StatusCode -eq 200) { $healthy = $true; break }
        } catch {}
        Start-Sleep -Seconds 5
    }
    if (-not $healthy) { throw 'Healthcheck nao confirmado. Backend SQL preservado.' }
    $stage = 'conferencia_final'
    $final = Invoke-Migration @('--check-database')
    if (-not $final.autoridade_inicializada -or -not $final.relatorio_sql_validado) {
        throw 'Autoridade SQL nao confirmada.'
    }
    Write-Output 'Grupo de firmware em SQL exclusivo; HTTP 200; SQLite de jobs preservado; inventario fora da leitura SQLite.'
    Write-Output ('Preparacao restrita: ' + $folder)
    Write-Output 'Backup novo preservado; catalogo lido, restauracao deste dump novo nao testada.'
    Write-Output 'Tela e coleta real ainda precisam de conferencia. Nao repetir carga nem remover flags.'
} catch {
    Write-Output ('Ativacao interrompida na etapa: ' + $stage)
    if ($folder) { Write-Output ('Preparacao para conferencia/retomada: ' + $folder) }
    if ($taskDisabled -and -not $loadAttempted) {
        try {
            Enable-ScheduledTask -TaskName 'AutomacaoWebStartup' -ErrorAction Stop | Out-Null
            & $service -Action start -ProjectDir $root -Port 5000
            Write-Output 'Carga nao tentada; reinicio do backend legado solicitado.'
        } catch { Write-Output 'Reinicio anterior a carga nao confirmado.' }
    } elseif ($loadAttempted -and -not $sqlSelected) {
        Write-Output 'Carga pode existir. Nao reiniciar escritores ou repetir sem conferencia SQL.'
    } else {
        Write-Output 'Preserve o backend selecionado. Nao remover flags nem voltar ao inventario SQLite automaticamente.'
    }
    throw 'Envie somente etapa e retorno sanitizado. Nao repetir automaticamente.'
}
