[CmdletBinding()]
param(
    [ValidatePattern('^sentinel_alertad_v2_directory_[0-9]{8}_[0-9]{6}_[0-9]{3}$')]
    [string]$TemplateDatabase,
    [switch]$SomentePlano
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($SomentePlano) {
    'Conferir isolado sintetico de diretorio aprovado; criar nova copia; aplicar somente 068 nela.'
    'Comparar escopo, painel, sino, resumos e detalhes paginados SQL com referencia temporaria.'
    'Ensaiar revisoes, heartbeat por componente, rollback e concorrencia; preservar producao e isolados.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or -not $TemplateDatabase) { throw 'Execute no Rigel com o isolado de diretorio aprovado.' }
Set-Location -LiteralPath 'C:\Automacao'
$python = 'C:\Automacao\.venv31410\Scripts\python.exe'
$bin = 'C:\Program Files\PostgreSQL\18\bin'
$database = 'sentinel_alertad_v2_publication_' + (Get-Date -Format 'yyyyMMdd_HHmmss_fff')
$stage = 'template_sintetico_aprovado'
try {
    & $python -B -X utf8 -c 'from scripts.database.postgresql_backup import runtime_guard; runtime_guard()'
    if ($LASTEXITCODE -ne 0) { throw 'Contexto nao confirmado.' }
    @'
BEGIN TRANSACTION READ ONLY;
DO $$
DECLARE obj record; n bigint;
BEGIN
    IF current_database() !~ '^sentinel_alertad_v2_directory_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR current_user<>'sentinel_admin' OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/')<>'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Template/instancia Sentinel divergente.'; END IF;
    IF (SELECT count(*) FROM pg_catalog.pg_tables WHERE schemaname='operacional')<>31
       OR (SELECT count(*) FROM operacional.alertad_v2_source_control)<>4
       OR (SELECT count(*) FROM operacional.alertad_v2_source_control
           WHERE (store_kind='capture' AND application_id=1094997554 AND schema_version=3)
              OR (store_kind='effects' AND application_id=1094993202 AND schema_version=2)
              OR (store_kind='directory' AND application_id=1094997042 AND schema_version=2)
              OR (store_kind='commands' AND application_id=1094992690 AND schema_version=1))<>4
    THEN RAISE EXCEPTION 'Template sintetico aprovado nao confirmado.'; END IF;
    FOR obj IN SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname='operacional' LOOP
        EXECUTE format('SELECT count(*) FROM (SELECT 1 FROM operacional.%I LIMIT 5001) bounded',obj.tablename) INTO n;
        IF n>5000 THEN RAISE EXCEPTION 'Template excede limite sintetico.'; END IF;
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
    $stage = 'schema_068'
    & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $database -W -v ON_ERROR_STOP=1 -f '.\scripts\database\sql\068_alertad_v2_publication.sql'
    if ($LASTEXITCODE -ne 0) { throw 'Schema do novo isolado nao confirmado.' }
    $stage = 'leitores_e_publicacao_sinteticos'
    & $python -B -X utf8 '.\scripts\database\rehearse_alertad_v2_publication.py' --database $database
    if ($LASTEXITCODE -ne 0) { throw 'Leitores/publicacao nao confirmados.' }
    'Leitores e publicacao ensaiados somente na nova copia; fontes, isolados anteriores e producao preservados.'
    Write-Output ('Novo isolado mantido: ' + $database)
} catch {
    Write-Output ('Etapa: ' + $stage)
    Write-Output ('Nome reservado do novo isolado: ' + $database)
    throw 'Preserve os isolados; envie o retorno sem repetir automaticamente. Producao nao ativada.'
}
