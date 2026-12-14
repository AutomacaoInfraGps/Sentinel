[CmdletBinding()]
param([switch]$SomentePlano, [string]$ExpectedDigest)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($SomentePlano) {
    Write-Output 'Copia restrita dos metadados; digest exato da simulacao revisada.'
    Write-Output 'Backup de sentinel e restauracao com proprietarios e ACLs em banco novo restrito.'
    Write-Output '040 somente no banco isolado; carga com rollback obrigatorio e conferencia posterior.'
    Write-Output 'Sem parar web, ativar backend, alterar roles globais ou consultar equipamentos.'
    return
}

if ($env:COMPUTERNAME -ne 'RIGEL' -or
    ($env:SENTINEL_RUNTIME_MODE -and $env:SENTINEL_RUNTIME_MODE -ne 'production')) {
    throw 'Execute somente no Rigel de producao.'
}
if ($ExpectedDigest -cnotmatch '^[0-9a-f]{64}$') {
    throw 'Informe -ExpectedDigest com o digest exato da simulacao revisada.'
}

$root = 'C:\Automacao'
$bin = 'C:\Program Files\PostgreSQL\18\bin'
$backupRoot = 'E:\Sentinel\PostgreSQL\backups'
$python = Join-Path $root '.venv31410\Scripts\python.exe'
$migration = Join-Path $root 'scripts\database\migrate_switch_metadata.py'
$ddl = Join-Path $root 'scripts\database\sql\040_switch_metadata_repository.sql'
$source = Join-Path $root 'output\switches_metadata.json'

function Invoke-Pg {
    param([string]$Tool, [string[]]$Arguments)
    & (Join-Path $bin $Tool) @Arguments
    if ($LASTEXITCODE -ne 0) { throw ('Etapa PostgreSQL falhou: ' + $Tool) }
}

function Invoke-AuditSql {
    param([string]$Database, [string]$Sql)
    $Sql | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 `
        -U sentinel_admin -d $Database -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) { throw 'Conferencia SQL nao confirmada.' }
}

foreach ($path in @($python, $migration, $ddl, $source) + @(
    'pg_dump.exe', 'pg_restore.exe', 'createdb.exe', 'psql.exe' |
        ForEach-Object { Join-Path $bin $_ })) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw 'Dependencia ausente. Nenhuma preparacao iniciada.'
    }
}
foreach ($path in @('E:\Sentinel', 'E:\Sentinel\PostgreSQL', $backupRoot)) {
    $item = Get-Item -LiteralPath $path -Force
    if (-not $item.PSIsContainer -or
        ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Pasta de backup ausente ou redirecionada. Preparacao cancelada.'
    }
}

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$taskUser = (Get-ScheduledTask -TaskName 'AutomacaoWebStartup').Principal.UserId
if ($taskUser -match '^S-1-') {
    $taskSid = [Security.Principal.SecurityIdentifier]::new($taskUser)
} else {
    $taskSid = [Security.Principal.NTAccount]::new($taskUser).Translate(
        [Security.Principal.SecurityIdentifier])
}
if ($identity.User.Value -ne $taskSid.Value) {
    throw 'Execute na mesma conta Windows da tarefa web para conferir o acesso SQL.'
}

$stage = 'preflight'
$database = $null
$folder = $null
try {
    Invoke-AuditSql 'sentinel' @'
BEGIN TRANSACTION READ ONLY;
DO $$
BEGIN
    IF current_database() <> 'sentinel' OR current_user <> 'sentinel_admin'
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'), chr(92), '/') <> 'E:/Sentinel/PostgreSQL/data'
       OR NOT pg_has_role(current_user, 'sentinel_owner', 'MEMBER')
       OR to_regclass('operacional.switch_metadata_runtime') IS NOT NULL
    THEN RAISE EXCEPTION 'Contexto inesperado; nenhum ensaio iniciado.';
    END IF;
END $$;
COMMIT;
'@

    $stamp = Get-Date -Format 'yyyyMMdd_HHmmss_fff'
    $database = 'sentinel_switch_metadata_rehearsal_' + $stamp
    if ($database -cnotmatch '^sentinel_switch_metadata_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$') {
        throw 'Nome do banco isolado invalido.'
    }
    $folder = Join-Path $backupRoot ('switch-metadata-rehearsal-' + $stamp)
    # Restrict the empty folder before placing source data or a dump inside it.
    New-Item -ItemType Directory -Path $folder -ErrorAction Stop | Out-Null
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($sid in @($identity.User.Value, 'S-1-5-18', 'S-1-5-32-544') | Select-Object -Unique) {
        $rule = [Security.AccessControl.FileSystemAccessRule]::new(
            [Security.Principal.SecurityIdentifier]::new($sid), 'FullControl',
            'ContainerInherit,ObjectInherit', 'None', 'Allow')
        $acl.AddAccessRule($rule)
    }
    Set-Acl -LiteralPath $folder -AclObject $acl
    $dump = Join-Path $folder 'sentinel.dump'
    $frozen = Join-Path $folder 'switches-metadata.json'

    $stage = 'origem_congelada'
    Copy-Item -LiteralPath $source -Destination $frozen -ErrorAction Stop
    $output = & $python -B -X utf8 $migration --source $frozen
    if ($LASTEXITCODE -ne 0) { throw 'Simulacao da copia nao confirmada.' }
    $simulation = ($output -join "`n") | ConvertFrom-Json
    if ($simulation.modo -ne 'simulacao_sem_banco' -or
        $simulation.digest_carga -cne $ExpectedDigest) {
        throw 'Fonte diferente da simulacao revisada. Nenhum banco isolado criado.'
    }
    $output | Write-Output

    $stage = 'backup'
    Invoke-Pg 'pg_dump.exe' @('-h', '127.0.0.1', '-p', '5433', '-U', 'sentinel_admin',
        '-W', '-Fc', '--file', $dump, 'sentinel')
    if ((Get-Item -LiteralPath $dump).Length -le 0) { throw 'Backup vazio.' }
    & (Join-Path $bin 'pg_restore.exe') --list $dump | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Catalogo do backup ilegivel.' }

    $stage = 'criacao_banco_isolado'
    Invoke-Pg 'createdb.exe' @('-h', '127.0.0.1', '-p', '5433', '-U', 'sentinel_admin',
        '-W', '--template=template0', '--owner=sentinel_admin', $database)
    Invoke-AuditSql 'postgres' @"
REVOKE ALL ON DATABASE "$database" FROM PUBLIC;
GRANT CONNECT ON DATABASE "$database" TO sentinel_collector;
"@

    $stage = 'restauracao'
    # Preserve ownership and grants, matching the collector's production permissions.
    Invoke-Pg 'pg_restore.exe' @('-h', '127.0.0.1', '-p', '5433', '-U', 'sentinel_admin',
        '-W', '--dbname', $database, '--exit-on-error', '--single-transaction', $dump)

    $stage = 'ddl_isolado'
    Invoke-Pg 'psql.exe' @('-X', '-q', '-h', '127.0.0.1', '-p', '5433', '-U',
        'sentinel_admin', '-d', $database, '-W', '-v', 'ON_ERROR_STOP=1', '-f', $ddl)

    $stage = 'ensaio_revertido'
    & $python -B -X utf8 $migration --source $frozen --rehearse-db $database `
        --expected-digest $ExpectedDigest
    if ($LASTEXITCODE -ne 0) { throw 'Ensaio nao confirmado.' }

    $stage = 'conferencia_rollback'
    $rollbackSql = @'
BEGIN TRANSACTION READ ONLY;
DO $$
BEGIN
    IF current_database() <> '__DATABASE__'
       OR EXISTS (SELECT 1 FROM operacional.switch_metadata_runtime)
    THEN RAISE EXCEPTION 'Rollback nao confirmado no banco isolado.';
    END IF;
END $$;
COMMIT;
'@
    Invoke-AuditSql $database ($rollbackSql.Replace('__DATABASE__', $database))

    Write-Output 'Ensaio de metadados revertido e autoridade isolada vazia confirmados.'
    Write-Output ('Banco isolado mantido: ' + $database)
    Write-Output ('Backup e copia restrita: ' + $folder)
    Write-Output 'Producao nao ativada. Web e escritores nao foram parados por este script.'
} catch {
    Write-Output ('Preparacao interrompida na etapa: ' + $stage)
    if ($database) { Write-Output ('Nome reservado para o banco isolado: ' + $database) }
    if ($folder) { Write-Output ('Pasta de diagnostico/backup: ' + $folder) }
    throw 'Nao repetir automaticamente. Envie apenas a etapa e o retorno sanitizado, sem dados ou senhas.'
}
