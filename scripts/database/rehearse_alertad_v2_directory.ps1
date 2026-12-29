[CmdletBinding()]
param(
    [ValidatePattern('^sentinel_alertad_v2_effects_[0-9]{8}_[0-9]{6}_[0-9]{3}$')]
    [string]$TemplateDatabase,
    [switch]$SomentePlano
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($SomentePlano) {
    'Conferir copia sintetica de efeitos aprovada; criar novo isolado; aplicar somente 067 nele.'
    'Comparar nove tabelas de diretorio e duas de comandos com referencia SQLite temporaria.'
    'Preservar captura/efeitos e todos os isolados; sem AD, envio externo, web ou worker real.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or -not $TemplateDatabase) { throw 'Execute no Rigel com o isolado de efeitos aprovado.' }
Set-Location -LiteralPath 'C:\Automacao'
$python = 'C:\Automacao\.venv31410\Scripts\python.exe'
$bin = 'C:\Program Files\PostgreSQL\18\bin'
$database = 'sentinel_alertad_v2_directory_' + (Get-Date -Format 'yyyyMMdd_HHmmss_fff')
$stage = 'template_sintetico_aprovado'
try {
    & $python -B -X utf8 -c 'from scripts.database.postgresql_backup import runtime_guard; runtime_guard()'
    if ($LASTEXITCODE -ne 0) { throw 'Contexto nao confirmado.' }
    @'
BEGIN TRANSACTION READ ONLY;
DO $$
DECLARE obj record; populated boolean; n bigint;
BEGIN
    IF current_database() !~ '^sentinel_alertad_v2_effects_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR current_user<>'sentinel_admin' OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/')<>'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Template/instancia Sentinel divergente.'; END IF;
    IF (SELECT count(*) FROM pg_catalog.pg_tables WHERE schemaname='operacional')<>31
       OR (SELECT count(*) FROM operacional.alertad_v2_source_control)<>2
       OR NOT EXISTS(SELECT 1 FROM operacional.alertad_v2_source_control WHERE store_kind='capture' AND application_id=1094997554 AND schema_version=3)
       OR NOT EXISTS(SELECT 1 FROM operacional.alertad_v2_source_control WHERE store_kind='effects' AND application_id=1094993202 AND schema_version=2)
       OR EXISTS(SELECT 1 FROM operacional.alertad_v2_table_control WHERE store_kind NOT IN ('capture','effects'))
    THEN RAISE EXCEPTION 'Template sintetico de captura e efeitos nao confirmado.'; END IF;
    FOR obj IN SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname='operacional' LOOP
        EXECUTE format('SELECT count(*) FROM (SELECT 1 FROM operacional.%I LIMIT 5001) bounded',obj.tablename) INTO n;
        IF n>5000 THEN RAISE EXCEPTION 'Template excede limite sintetico.'; END IF;
        IF obj.tablename ~ '^alertad_v2_(directory|commands)_' AND n<>0
        THEN RAISE EXCEPTION 'Diretorio/mailbox do template nao estao vazios.'; END IF;
    END LOOP;
END $$;
COMMIT;
'@ | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $TemplateDatabase -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) { throw 'Template nao confirmado; nenhuma copia criada.' }
    $stage = 'nova_copia_isolada'
    & (Join-Path $bin 'createdb.exe') -h 127.0.0.1 -p 5433 -U sentinel_admin -W --template=$TemplateDatabase --owner=sentinel_admin $database
    if ($LASTEXITCODE -ne 0) { throw 'Copia isolada nao criada.' }
    @"
REVOKE ALL ON DATABASE "$database" FROM PUBLIC;
GRANT CONNECT ON DATABASE "$database" TO sentinel_collector;
"@ | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d postgres -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) { throw 'Restricao nao confirmada.' }
    $stage = 'permissoes_067'
    & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $database -W -v ON_ERROR_STOP=1 -f '.\scripts\database\sql\067_alertad_v2_directory_mailbox.sql'
    if ($LASTEXITCODE -ne 0) { throw 'Permissoes do novo isolado nao confirmadas.' }
    $stage = 'diretorio_mailbox_e_referencia_sinteticos'
    & $python -B -X utf8 '.\scripts\database\rehearse_alertad_v2_directory.py' --database $database
    if ($LASTEXITCODE -ne 0) { throw 'Diretorio/mailbox nao confirmados.' }
    'Diretorio e mailbox ensaiados somente na nova copia; fontes, efeitos anteriores e producao preservados.'
    Write-Output ('Novo isolado mantido: ' + $database)
} catch {
    Write-Output ('Etapa: ' + $stage)
    Write-Output ('Nome reservado do novo isolado: ' + $database)
    throw 'Preserve os isolados; envie o retorno sem repetir automaticamente. Producao nao ativada.'
}
