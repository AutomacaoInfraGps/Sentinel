[CmdletBinding()]
param([string]$SourceDatabase, [switch]$SomentePlano)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($SomentePlano) {
    'Conferir o modelo 058 vazio no isolado anterior, sem altera-lo.'
    'Criar banco core novo por template do isolado; aplicar 059 somente no novo.'
    'Conferir admissao, CAS, claims, retries e ocorrencias com eventos sinteticos.'
    'Sem SQLite, AD, notificadores, reinicio ou selecao de backend.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or $SourceDatabase -cnotmatch '^sentinel_alertad_v1_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$') {
    throw 'Execute no Rigel com o nome exato do isolado 058 conferido.'
}
$root = 'C:\Automacao'
Set-Location -LiteralPath $root
$bin = 'C:\Program Files\PostgreSQL\18\bin'
$python = Join-Path $root '.venv31410\Scripts\python.exe'
$program = Join-Path $root 'scripts\database\rehearse_alertad_v1_core.py'
$ddl = Join-Path $root 'scripts\database\sql\059_alertad_v1_isolated_core.sql'
$account = [string](Get-ScheduledTask -TaskName 'AutomacaoWebStartup').Principal.UserId
$sid = if ($account -match '^S-1-') { $account } else {
    ([Security.Principal.NTAccount]::new($account).Translate([Security.Principal.SecurityIdentifier])).Value
}
if ($sid -ne [Security.Principal.WindowsIdentity]::GetCurrent().User.Value) {
    throw 'Execute na mesma conta Windows da web.'
}
foreach ($path in @($python,$program,$ddl) + @('psql.exe','createdb.exe' | ForEach-Object { Join-Path $bin $_ })) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw 'Dependencia ausente.' }
}
# Same routing guard as the Python tools, before any PostgreSQL subprocess.
& $python -B -X utf8 -c 'from scripts.database.postgresql_backup import runtime_guard; runtime_guard()'
if ($LASTEXITCODE -ne 0) { throw 'Contexto local nao confirmado.' }
$database = 'sentinel_alertad_v1_core_' + (Get-Date -Format 'yyyyMMdd_HHmmss_fff')
$stage = 'preflight_origem_isolada'
try {
    @'
BEGIN TRANSACTION READ ONLY;
DO $$
DECLARE table_name text; total bigint;
BEGIN
    IF current_database() !~ '^sentinel_alertad_v1_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR current_user <> 'sentinel_admin' OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/') <> 'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Origem isolada inesperada.';
    END IF;
    FOREACH table_name IN ARRAY ARRAY['state','events','deliveries','event_identity_aliases',
       'collection_checkpoints','operational_occurrences','runtime_metadata','monitored_accounts',
       'authentication_events','authentication_state','account_alerts','account_lockouts','lockout_history']
    LOOP
        EXECUTE format('SELECT count(*) FROM operacional.%I','alertad_v1_'||table_name) INTO total;
        IF total <> 0 THEN RAISE EXCEPTION 'Modelo de origem nao esta vazio.'; END IF;
    END LOOP;
END $$;
COMMIT;
'@ | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $SourceDatabase -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) { throw 'Origem isolada nao confirmada.' }
    $stage = 'criacao_nova_copia'
    & (Join-Path $bin 'createdb.exe') -h 127.0.0.1 -p 5433 -U sentinel_admin -W --owner=sentinel_admin --template=$SourceDatabase $database
    if ($LASTEXITCODE -ne 0) { throw 'Nova copia nao criada.' }
    @"
REVOKE ALL ON DATABASE "$database" FROM PUBLIC;
GRANT CONNECT ON DATABASE "$database" TO sentinel_collector;
"@ | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d postgres -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) { throw 'Restricao de acesso nao confirmada.' }
    $stage = 'schema_core_isolado'
    & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $database -W -v ON_ERROR_STOP=1 -f $ddl
    if ($LASTEXITCODE -ne 0) { throw 'Schema isolado nao confirmado.' }
    $stage = 'nucleo_sintetico'
    & $python -B -X utf8 $program --database $database
    if ($LASTEXITCODE -ne 0) { throw 'Ensaio do nucleo nao confirmado.' }
    'Nucleo ensaiado somente na nova copia; origem 058 e producao preservadas.'
    Write-Output ('Dados sinteticos mantidos no isolado: ' + $database)
} catch {
    Write-Output ('Ensaio interrompido na etapa: ' + $stage)
    Write-Output ('Nome reservado do novo isolado: ' + $database)
    throw 'Preserve os dois isolados. Nao repetir automaticamente; envie somente o retorno sanitizado.'
}
