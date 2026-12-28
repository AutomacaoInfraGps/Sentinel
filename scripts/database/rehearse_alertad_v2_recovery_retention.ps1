[CmdletBinding()]
param(
    [ValidatePattern('^sentinel_alertad_v2_core_[0-9]{8}_[0-9]{6}_[0-9]{3}$')]
    [string]$TemplateDatabase,
    [switch]$SomentePlano
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($SomentePlano) {
    'Conferir o nucleo sintetico aprovado e copiar para novo isolado de recuperacao.'
    'Aplicar 065 somente na copia; ensaiar recovery e retencao com progresso SQL.'
    'Preservar isolados anteriores e V1/V2 de producao; sem consulta AD nem envios.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or -not $TemplateDatabase) { throw 'Execute no Rigel com o nucleo V2 aprovado.' }
Set-Location -LiteralPath 'C:\Automacao'
$python = 'C:\Automacao\.venv31410\Scripts\python.exe'
$bin = 'C:\Program Files\PostgreSQL\18\bin'
$database = 'sentinel_alertad_v2_recovery_' + (Get-Date -Format 'yyyyMMdd_HHmmss_fff')
$stage = 'nucleo_sintetico_aprovado'
try {
    & $python -B -X utf8 -c 'from scripts.database.postgresql_backup import runtime_guard; runtime_guard()'
    if ($LASTEXITCODE -ne 0) { throw 'Contexto nao confirmado.' }
    @'
BEGIN TRANSACTION READ ONLY;
DO $$
DECLARE obj record; populated boolean;
BEGIN
    IF current_database() !~ '^sentinel_alertad_v2_core_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR current_user<>'sentinel_admin' OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/')<>'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Nucleo/instancia Sentinel divergente.'; END IF;
    IF (SELECT count(*) FROM pg_catalog.pg_tables WHERE schemaname='operacional')<>31
       OR (SELECT count(*) FROM operacional.alertad_v2_source_control)<>1
       OR NOT EXISTS(SELECT 1 FROM operacional.alertad_v2_source_control WHERE store_kind='capture' AND application_id=1094997554 AND schema_version=3)
       OR (SELECT count(*) FROM (SELECT 1 FROM operacional.alertad_v2_capture_capture_events LIMIT 1001) q)>1000
       OR EXISTS(SELECT 1 FROM operacional.alertad_v2_capture_capture_streams LIMIT 1)
       OR EXISTS(SELECT 1 FROM operacional.alertad_v2_capture_coverage_gaps LIMIT 1)
    THEN RAISE EXCEPTION 'Template nao corresponde ao nucleo sintetico aprovado.'; END IF;
    FOR obj IN SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname='operacional'
        AND tablename NOT LIKE 'alertad_v2_capture_%'
        AND tablename NOT IN ('alertad_v2_source_control','alertad_v2_table_control') LOOP
        EXECUTE format('SELECT EXISTS(SELECT 1 FROM operacional.%I LIMIT 1)',obj.tablename) INTO populated;
        IF populated THEN RAISE EXCEPTION 'Outro dominio do template nao esta vazio.'; END IF;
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
    $stage = 'schema_e_permissoes_065'
    & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $database -W -v ON_ERROR_STOP=1 -f '.\scripts\database\sql\065_alertad_v2_recovery_retention.sql'
    if ($LASTEXITCODE -ne 0) { throw 'Schema da nova copia nao confirmado.' }
    $stage = 'recuperacao_e_retencao_sinteticas'
    & $python -B -X utf8 '.\scripts\database\rehearse_alertad_v2_recovery_retention.py' --database $database
    if ($LASTEXITCODE -ne 0) { throw 'Ensaio nao confirmado.' }
    'Recuperacao e retencao ensaiadas somente na nova copia; nucleo anterior e producao preservados.'
    Write-Output ('Novo isolado mantido: ' + $database)
} catch {
    Write-Output ('Etapa: ' + $stage)
    Write-Output ('Nome reservado do novo isolado: ' + $database)
    throw 'Preserve os isolados; envie o retorno sem repetir automaticamente. Producao nao ativada.'
}
