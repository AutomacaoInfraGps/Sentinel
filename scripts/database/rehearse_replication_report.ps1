[CmdletBinding()]
param([switch]$SomentePlano, [string]$ExpectedDigest)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($SomentePlano) {
    Write-Output 'Copia restrita das duas fontes de replicacao e digest revisado.'
    Write-Output 'Backup de sentinel, restauracao com ACLs em banco novo restrito e 043 somente nele.'
    Write-Output 'Carga transacional revertida; autoridade vazia e espelho legado anterior conferidas.'
    Write-Output 'Sem parar web, ativar backend, alterar roles globais ou consultar equipamentos.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or
    ($env:SENTINEL_RUNTIME_MODE -and $env:SENTINEL_RUNTIME_MODE -ne 'production')) {
    throw 'Execute somente no Rigel de producao.'
}
if ($ExpectedDigest -and $ExpectedDigest -cnotmatch '^[0-9a-f]{64}$') {
    throw 'Informe -ExpectedDigest com o digest exato da simulacao revisada.'
}

$root = 'C:\Automacao'
$bin = 'C:\Program Files\PostgreSQL\18\bin'
$backupRoot = 'E:\Sentinel\PostgreSQL\backups'
$python = Join-Path $root '.venv31410\Scripts\python.exe'
$migration = Join-Path $root 'scripts\database\migrate_replication_report.py'
$ddl = Join-Path $root 'scripts\database\sql\043_replication_report_repository.sql'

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

foreach ($path in @($python, $migration, $ddl) + @(
    'pg_dump.exe', 'pg_restore.exe', 'createdb.exe', 'psql.exe' |
        ForEach-Object { Join-Path $bin $_ })) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw 'Dependencia ausente.' }
}
foreach ($path in @('E:\Sentinel', 'E:\Sentinel\PostgreSQL', $backupRoot)) {
    $item = Get-Item -LiteralPath $path -Force
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Pasta de backup ausente ou redirecionada.'
    }
}
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$taskUser = (Get-ScheduledTask -TaskName 'AutomacaoWebStartup').Principal.UserId
if ($taskUser -match '^S-1-') {
    $taskSid = [Security.Principal.SecurityIdentifier]::new($taskUser)
} else {
    $taskSid = [Security.Principal.NTAccount]::new($taskUser).Translate([Security.Principal.SecurityIdentifier])
}
if ($identity.User.Value -ne $taskSid.Value) { throw 'Execute na mesma conta Windows da tarefa web.' }

$stage = 'origem_configurada'
$database = $null
$folder = $null
try {
    $stage = 'preflight'
    Invoke-AuditSql 'sentinel' @'
BEGIN TRANSACTION READ ONLY;
DO $$
BEGIN
    IF current_database() <> 'sentinel' OR current_user <> 'sentinel_admin'
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'), chr(92), '/') <> 'E:/Sentinel/PostgreSQL/data'
       OR NOT pg_has_role(current_user, 'sentinel_owner', 'MEMBER')
       OR to_regclass('operacional.replication_report_runtime') IS NOT NULL
       OR NOT EXISTS (SELECT 1 FROM operacional.fontes_replicacao_ad WHERE id='sentinel_replicacao_ad_local')
    THEN RAISE EXCEPTION 'Contexto inesperado; nenhum ensaio iniciado.';
    END IF;
END $$;
COMMIT;
'@
    $stamp = Get-Date -Format 'yyyyMMdd_HHmmss_fff'
    $database = 'sentinel_replication_report_rehearsal_' + $stamp
    if ($database -cnotmatch '^sentinel_replication_report_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$') {
        throw 'Nome do banco isolado invalido.'
    }
    $folder = Join-Path $backupRoot ('replication-report-rehearsal-' + $stamp)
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
    $frozen = Join-Path $folder 'relatorio-replicacao.json'
    $stage = 'origem_congelada'
    $freeze = @'
import sys
from pathlib import Path
from scripts.database.migrate_replication_report import capture_live
from services.replication_report_storage import enabled
try:
    if enabled():
        raise RuntimeError()
    raw = capture_live()
    with Path(sys.argv[1]).open('xb') as stream:
        stream.write(raw)
    print('{"copia_congelada_confirmada": true}')
except Exception:
    print('{"copia_congelada_confirmada": false}')
    sys.exit(1)
'@
    Push-Location $root
    try {
        $freeze | & $python -B -X utf8 - $frozen
        if ($LASTEXITCODE -ne 0) { throw 'Copia das duas fontes nao confirmada.' }
    } finally { Pop-Location }
    $output = & $python -B -X utf8 $migration --source $frozen
    if ($LASTEXITCODE -ne 0) { throw 'Simulacao nao confirmada.' }
    $simulation = ($output -join "`n") | ConvertFrom-Json
    if ($simulation.modo -ne 'simulacao_relatorio_replicacao_sem_banco' -or
        ($ExpectedDigest -and $simulation.digest_carga -cne $ExpectedDigest)) {
        throw 'Fonte diferente da simulacao revisada.'
    }
    $output | Write-Output
    if (-not $ExpectedDigest) {
        if ((Read-Host 'Confira as contagens acima. Digite ENSAIAR para testar apenas no banco isolado') -cne 'ENSAIAR') {
            throw 'Ensaio cancelado antes do backup e da criacao do banco.'
        }
        $ExpectedDigest = [string]$simulation.digest_carga
    }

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
    Invoke-Pg 'pg_restore.exe' @('-h', '127.0.0.1', '-p', '5433', '-U', 'sentinel_admin',
        '-W', '--dbname', $database, '--exit-on-error', '--single-transaction', $dump)
    $stage = 'ddl_isolado'
    Invoke-Pg 'psql.exe' @('-X', '-q', '-h', '127.0.0.1', '-p', '5433', '-U',
        'sentinel_admin', '-d', $database, '-W', '-v', 'ON_ERROR_STOP=1', '-f', $ddl)
    $stage = 'ensaio_revertido'
    & $python -B -X utf8 $migration --source $frozen --rehearse-db $database --expected-digest $ExpectedDigest
    if ($LASTEXITCODE -ne 0) { throw 'Ensaio nao confirmado.' }
    Write-Output 'Ensaio revertido; autoridade vazia e espelho legado anterior conferidas.'
    Write-Output ('Banco isolado mantido: ' + $database)
    Write-Output ('Backup e copia restrita: ' + $folder)
    Write-Output 'Producao nao ativada. Web e escritores nao foram parados por este script.'
} catch {
    Write-Output ('Preparacao interrompida na etapa: ' + $stage)
    if ($database) { Write-Output ('Nome reservado para o banco isolado: ' + $database) }
    if ($folder) { Write-Output ('Pasta de diagnostico/backup: ' + $folder) }
    throw 'Nao repetir automaticamente. Envie somente a etapa e o retorno sanitizado, sem dados ou senhas.'
}
