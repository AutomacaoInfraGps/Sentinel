[CmdletBinding(DefaultParameterSetName='New')]
param(
    [Parameter(ParameterSetName='New')]
    [ValidatePattern('^sentinel_alertad_v2_publication_[0-9]{8}_[0-9]{6}_[0-9]{3}$')]
    [string]$TemplateDatabase,
    [Parameter(ParameterSetName='Resume')]
    [ValidatePattern('^sentinel_alertad_v2_runtime_[0-9]{8}_[0-9]{6}_[0-9]{3}$')]
    [string]$ResumeDatabase,
    [switch]$SomentePlano
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($SomentePlano) {
    if ($ResumeDatabase) {
        'Conferir somente leitura: geracao zero, nenhum dono, retencao vazia e ausencia de dados deste ensaio.'
        'Se confirmado, continuar no isolado existente sem createdb, DDL ou recarga; caso contrario, recusar.'
    } else {
        'Conferir isolado de publicacao aprovado; criar outra copia; aplicar 069 somente nela.'
    }
    'Executar Runtime, DirectoryService e PublicationService originais com SQL, fonte e AD sinteticos.'
    'Conferir reinicio, dono unico, fencing e rollback na perda de sessao; preservar workers e producao.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or (-not $TemplateDatabase -and -not $ResumeDatabase)) { throw 'Execute no Rigel com o template aprovado ou retomada explicita do isolado inicial.' }
Set-Location -LiteralPath 'C:\Automacao'
$python = 'C:\Automacao\.venv31410\Scripts\python.exe'
$bin = 'C:\Program Files\PostgreSQL\18\bin'
$database = if ($ResumeDatabase) { $ResumeDatabase } else { 'sentinel_alertad_v2_runtime_' + (Get-Date -Format 'yyyyMMdd_HHmmss_fff') }
$stage = 'template_sintetico_aprovado'
try {
    & $python -B -X utf8 -c 'from scripts.database.postgresql_backup import runtime_guard; runtime_guard()'
    if ($LASTEXITCODE -ne 0) { throw 'Contexto nao confirmado.' }
    if ($ResumeDatabase) {
        $stage = 'retomada_pre_inicio_somente_leitura'
        & $python -B -X utf8 '.\scripts\database\rehearse_alertad_v2_runtime.py' --database $database --check-prestart
        if ($LASTEXITCODE -ne 0) { throw 'Retomada recusada; preserve o isolado sem repetir carga.' }
    } else {
    @'
BEGIN TRANSACTION READ ONLY;
DO $$
DECLARE obj record; n bigint;
BEGIN
    IF current_database() !~ '^sentinel_alertad_v2_publication_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR current_user<>'sentinel_admin' OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/')<>'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Template/instancia Sentinel divergente.'; END IF;
    IF (SELECT count(*) FROM pg_catalog.pg_tables WHERE schemaname='operacional')<>37
       OR (SELECT count(*) FROM operacional.alertad_v2_source_control)<>4
       OR (SELECT count(*) FROM operacional.alertad_v2_source_control
           WHERE (store_kind='capture' AND application_id=1094997554 AND schema_version=3)
              OR (store_kind='effects' AND application_id=1094993202 AND schema_version=2)
              OR (store_kind='directory' AND application_id=1094997042 AND schema_version=2)
              OR (store_kind='commands' AND application_id=1094992690 AND schema_version=1))<>4
       OR NOT EXISTS(SELECT 1 FROM operacional.alertad_v2_publication_metadata WHERE singleton=1 AND application_id=1094996018 AND schema_version=1)
       OR NOT EXISTS(SELECT 1 FROM operacional.alertad_v2_scope_head WHERE singleton=1)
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
    $stage = 'schema_069'
    & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $database -W -v ON_ERROR_STOP=1 -f '.\scripts\database\sql\069_alertad_v2_runtime.sql'
    if ($LASTEXITCODE -ne 0) { throw 'Schema do novo isolado nao confirmado.' }
    }
    $stage = 'runtime_e_ownership_sinteticos'
    & $python -B -X utf8 '.\scripts\database\rehearse_alertad_v2_runtime.py' --database $database
    if ($LASTEXITCODE -ne 0) { throw 'Runtime nao confirmado.' }
    'Runtime SQL ensaiado somente na nova copia; fontes, isolados anteriores e workers V1/V2 preservados.'
    Write-Output ('Novo isolado mantido: ' + $database)
} catch {
    Write-Output ('Etapa: ' + $stage)
    Write-Output ('Nome reservado do novo isolado: ' + $database)
    throw 'Preserve os isolados; envie o retorno sem repetir automaticamente. Producao nao ativada.'
}
