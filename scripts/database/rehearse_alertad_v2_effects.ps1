[CmdletBinding()]
param(
    [ValidatePattern('^sentinel_alertad_v2_model_[0-9]{8}_[0-9]{6}_[0-9]{3}$')]
    [string]$TemplateDatabase,
    [switch]$SomentePlano
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($SomentePlano) {
    'Conferir modelo V2 vazio aprovado; copiar para novo isolado de efeitos; aplicar somente 066 nele.'
    'Comparar regras e doze tabelas SQL com referencia SQLite temporaria, usando apenas eventos sinteticos.'
    'Preservar V1/V2, fontes e isolados anteriores; sem AD, envio externo ou selecao de producao.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or -not $TemplateDatabase) { throw 'Execute no Rigel com o modelo vazio V2 aprovado.' }
Set-Location -LiteralPath 'C:\Automacao'
$python = 'C:\Automacao\.venv31410\Scripts\python.exe'
$bin = 'C:\Program Files\PostgreSQL\18\bin'
$database = 'sentinel_alertad_v2_effects_' + (Get-Date -Format 'yyyyMMdd_HHmmss_fff')
$stage = 'template_vazio_aprovado'
try {
    & $python -B -X utf8 -c 'from scripts.database.postgresql_backup import runtime_guard; runtime_guard()'
    if ($LASTEXITCODE -ne 0) { throw 'Contexto nao confirmado.' }
    @'
BEGIN TRANSACTION READ ONLY;
DO $$
DECLARE obj record; populated boolean;
BEGIN
    IF current_database() !~ '^sentinel_alertad_v2_model_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR current_user<>'sentinel_admin' OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/')<>'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Modelo/instancia Sentinel divergente.'; END IF;
    IF (SELECT count(*) FROM pg_catalog.pg_tables WHERE schemaname='operacional')<>31
    THEN RAISE EXCEPTION 'Modelo V2 de 29 tabelas e dois controles nao confirmado.'; END IF;
    FOR obj IN SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname='operacional' LOOP
        EXECUTE format('SELECT EXISTS(SELECT 1 FROM operacional.%I LIMIT 1)',obj.tablename) INTO populated;
        IF populated THEN RAISE EXCEPTION 'Modelo nao esta vazio.'; END IF;
    END LOOP;
END $$;
COMMIT;
'@ | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $TemplateDatabase -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) { throw 'Modelo nao confirmado; nenhuma copia criada.' }
    $stage = 'nova_copia_isolada'
    & (Join-Path $bin 'createdb.exe') -h 127.0.0.1 -p 5433 -U sentinel_admin -W --template=$TemplateDatabase --owner=sentinel_admin $database
    if ($LASTEXITCODE -ne 0) { throw 'Copia isolada nao criada.' }
    @"
REVOKE ALL ON DATABASE "$database" FROM PUBLIC;
GRANT CONNECT ON DATABASE "$database" TO sentinel_collector;
"@ | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d postgres -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) { throw 'Restricao nao confirmada.' }
    $stage = 'permissoes_066'
    & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $database -W -v ON_ERROR_STOP=1 -f '.\scripts\database\sql\066_alertad_v2_effects.sql'
    if ($LASTEXITCODE -ne 0) { throw 'Permissoes do novo isolado nao confirmadas.' }
    $stage = 'efeitos_e_referencia_sinteticos'
    & $python -B -X utf8 '.\scripts\database\rehearse_alertad_v2_effects.py' --database $database
    if ($LASTEXITCODE -ne 0) { throw 'Efeitos nao confirmados.' }
    'Efeitos sinteticos ensaiados somente na nova copia; fontes, isolados anteriores e producao preservados.'
    Write-Output ('Novo isolado mantido: ' + $database)
} catch {
    Write-Output ('Etapa: ' + $stage)
    Write-Output ('Nome reservado do novo isolado: ' + $database)
    throw 'Preserve os isolados; envie o retorno sem repetir automaticamente. Producao nao ativada.'
}
