[CmdletBinding()]
param(
    [ValidatePattern('^sentinel_alertad_v2_runtime_[0-9]{8}_[0-9]{6}_[0-9]{3}$')]
    [string]$TemplateDatabase,
    [ValidatePattern('^sentinel_alertad_v2_web_[0-9]{8}_[0-9]{6}_[0-9]{3}$')]
    [string]$ResumeDatabase,
    [switch]$SomenteConferir,
    [switch]$SenhaPopup,
    [switch]$SomentePlano
)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
if ($SomentePlano) {
    'Conferir template runtime aprovado e role API; copiar para novo isolado web; aplicar 070 somente nele.'
    'Provar ACLs com SET ROLE, painel/detalhes e admissao manual; sem criar login ou alterar membership global.'
    'Repreparar apenas health sintetico da nova copia para o relogio SQL; preservar producao e isolados anteriores.'
    'ResumeDatabase confere integralmente as tabelas contra o template, sem createdb/DDL/reset; SomenteConferir nao executa o ensaio.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or -not $TemplateDatabase) { throw 'Execute no Rigel com o runtime isolado aprovado.' }
if ($SomenteConferir -and -not $ResumeDatabase) { throw 'SomenteConferir exige ResumeDatabase.' }
Set-Location -LiteralPath 'C:\Automacao'
$python='C:\Automacao\.venv31410\Scripts\python.exe'
$bin='C:\Program Files\PostgreSQL\18\bin'
$database='sentinel_alertad_v2_web_'+(Get-Date -Format 'yyyyMMdd_HHmmss_fff')
if ($ResumeDatabase) { $database=$ResumeDatabase }
$stage='preflight_template_e_role'
try {
    & $python -B -X utf8 -c 'from scripts.database.postgresql_backup import runtime_guard; runtime_guard()'
    if ($LASTEXITCODE -ne 0) { throw 'Contexto nao confirmado.' }
    if ($ResumeDatabase) {
        $stage='conferencia_inicial_do_isolado_existente'
        $arguments=@('-B','-X','utf8','.\scripts\database\rehearse_alertad_v2_web_gateway.py',
            '--database',$database,'--template-database',$TemplateDatabase)
        if ($SomenteConferir) { $arguments+='--check-initial' } else { $arguments+='--resume-initial' }
        if ($SenhaPopup) { $arguments+='--password-gui' }
        & $python @arguments
        if ($LASTEXITCODE -ne 0) { throw 'Isolado nao confirmado; nenhuma recriacao/DDL/reset sera executada.' }
        Write-Output ('Isolado existente preservado: '+$database)
        return
    }
    @'
BEGIN TRANSACTION READ ONLY;
DO $$
DECLARE obj record; n bigint;
BEGIN
    IF current_database() !~ '^sentinel_alertad_v2_runtime_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR current_user<>'sentinel_admin' OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/')<>'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Template/instancia Sentinel divergente.'; END IF;
    IF NOT pg_catalog.pg_has_role(current_user,'sentinel_api','SET')
       OR EXISTS(SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='sentinel_api' AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls))
       OR pg_catalog.pg_has_role('sentinel_api','sentinel_owner','SET') OR pg_catalog.pg_has_role('sentinel_api','sentinel_owner','USAGE')
       OR pg_catalog.pg_has_role('sentinel_api','sentinel_collector','SET') OR pg_catalog.pg_has_role('sentinel_api','sentinel_collector','USAGE')
       OR EXISTS(SELECT 1 FROM pg_catalog.pg_roles r WHERE r.rolname IN
           ('pg_read_all_data','pg_write_all_data','pg_read_server_files','pg_write_server_files','pg_execute_server_program','pg_signal_backend')
           AND (pg_catalog.pg_has_role('sentinel_api'::name,r.oid,'SET') OR pg_catalog.pg_has_role('sentinel_api'::name,r.oid,'USAGE')))
    THEN RAISE EXCEPTION 'Prova de role API nao permitida; nenhuma membership sera alterada.'; END IF;
    IF (SELECT count(*) FROM pg_catalog.pg_tables WHERE schemaname='operacional')<>39
       OR (SELECT count(*) FROM operacional.alertad_v2_source_control)<>4
       OR NOT EXISTS(SELECT 1 FROM operacional.alertad_v2_worker_fence WHERE id=1 AND version=1 AND epoch>0 AND owner_pid IS NULL)
       OR EXISTS(SELECT 1 FROM operacional.alertad_v2_directory_jobs WHERE status='running')
       OR EXISTS(SELECT 1 FROM operacional.alertad_v2_commands_commands WHERE status IN ('pending','running'))
       OR EXISTS(SELECT 1 FROM operacional.alertad_v2_capture_queue_counters WHERE pending<>0)
    THEN RAISE EXCEPTION 'Runtime sintetico parado nao confirmado.'; END IF;
    FOR obj IN SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname='operacional' LOOP
        EXECUTE format('SELECT count(*) FROM (SELECT 1 FROM operacional.%I LIMIT 5001) bounded',obj.tablename) INTO n;
        IF n>5000 THEN RAISE EXCEPTION 'Template excede limite sintetico.'; END IF;
    END LOOP;
END $$;
COMMIT;
'@ | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $TemplateDatabase -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) { throw 'Template/role nao confirmados; nenhuma copia criada.' }
    $stage='nova_copia_web'
    & (Join-Path $bin 'createdb.exe') -h 127.0.0.1 -p 5433 -U sentinel_admin -W --template=$TemplateDatabase --owner=sentinel_admin $database
    if ($LASTEXITCODE -ne 0) { throw 'Nova copia nao criada.' }
    @"
REVOKE ALL ON DATABASE "$database" FROM PUBLIC;
GRANT CONNECT ON DATABASE "$database" TO sentinel_collector,sentinel_api;
"@ | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d postgres -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) { throw 'Restricao de conexao nao confirmada.' }
    $stage='gateway_070'
    & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $database -W -v ON_ERROR_STOP=1 -f '.\scripts\database\sql\070_alertad_v2_web_gateway.sql'
    if ($LASTEXITCODE -ne 0) { throw 'Gateway do novo isolado nao confirmado.' }
    $stage='contratos_e_permissoes_api'
    $arguments=@('-B','-X','utf8','.\scripts\database\rehearse_alertad_v2_web_gateway.py','--database',$database)
    if ($SenhaPopup) { $arguments+='--password-gui' }
    & $python @arguments
    if ($LASTEXITCODE -ne 0) { throw 'Gateway nao confirmado.' }
    'Gateway ensaiado somente na nova copia; logins, memberships, seletores e workers reais preservados.'
    Write-Output ('Novo isolado mantido: '+$database)
} catch {
    Write-Output ('Etapa: '+$stage)
    Write-Output ('Isolado desta etapa: '+$database)
    throw 'Preserve os isolados; envie o retorno sem repetir automaticamente. Producao nao ativada.'
}
