[CmdletBinding()]
param([switch]$SomentePlano,[string]$SourceDatabase)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
if ($SomentePlano) {
    Write-Output 'Clona somente o banco isolado anterior, aplica 057 na copia e testa dados sinteticos.'
    Write-Output 'Confere leitura historica, remontagem e exclusao transacional de historico/configuracao.'
    Write-Output 'Nao altera a origem isolada, producao, web, PAD ou tarefas. Mantem a copia em falha.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or
    ($env:SENTINEL_RUNTIME_MODE -and $env:SENTINEL_RUNTIME_MODE -ne 'production')) {
    throw 'Execute somente no Rigel de producao.'
}
if ($SourceDatabase -cnotmatch '^sentinel_access_review_config_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$') {
    throw 'Informe somente o banco isolado anterior.'
}
$root='C:\Automacao'
$python=Join-Path $root '.venv31410\Scripts\python.exe'
$bin='C:\Program Files\PostgreSQL\18\bin'
$psql=Join-Path $bin 'psql.exe'
$createdb=Join-Path $bin 'createdb.exe'
$ddl=Join-Path $root 'scripts\database\sql\057_access_review_configuration_retention.sql'
$test=Join-Path $root 'scripts\database\rehearse_access_review_configuration_provenance.py'
foreach ($path in @($python,$psql,$createdb,$ddl,$test)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw 'Dependencia ausente.' }
}
$identity=[Security.Principal.WindowsIdentity]::GetCurrent()
$taskUser=(Get-ScheduledTask -TaskName 'AutomacaoWebStartup').Principal.UserId
if ($taskUser -match '^S-1-') {
    $taskSid=[Security.Principal.SecurityIdentifier]::new($taskUser)
} else {
    $taskSid=[Security.Principal.NTAccount]::new($taskUser).Translate([Security.Principal.SecurityIdentifier])
}
if ($identity.User.Value -ne $taskSid.Value) { throw 'Execute na mesma conta Windows da tarefa web.' }
$stage='preflight_origem_isolada'
$database=$null
try {
    $preflight=@'
BEGIN TRANSACTION READ ONLY;
DO $$
BEGIN
    IF current_database() !~ '^sentinel_access_review_config_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR current_user<>'sentinel_admin' OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/')<>'E:/Sentinel/PostgreSQL/data'
       OR NOT pg_has_role(current_user,'sentinel_owner','MEMBER')
       OR to_regprocedure('operacional.purge_access_review_execution_configuration(text)') IS NOT NULL
       OR NOT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid=
           to_regclass('operacional.access_review_execution_configuration') AND attname='origem_tipo' AND NOT attisdropped)
    THEN RAISE EXCEPTION 'Origem isolada inesperada.'; END IF;
    IF NOT EXISTS (SELECT 1 FROM operacional.access_review_configuration_runtime WHERE id=1 AND revisao=2)
       OR (SELECT count(*) FROM operacional.access_review_execution_configuration)<>3
       OR EXISTS (SELECT 1 FROM operacional.access_review_execution_configuration WHERE origem_tipo<>'sql')
    THEN RAISE EXCEPTION 'Checkpoint anterior divergente.'; END IF;
END $$;
COMMIT;
'@
    $preflight | & $psql -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $SourceDatabase -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) { throw 'Preflight nao confirmado.' }
    $stamp=Get-Date -Format 'yyyyMMdd_HHmmss_fff'
    $database='sentinel_access_review_config_rehearsal_'+$stamp
    if ($database -ceq $SourceDatabase -or
        $database -cnotmatch '^sentinel_access_review_config_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$') {
        throw 'Destino isolado invalido.'
    }
    $stage='copia_do_isolado'
    & $createdb -h 127.0.0.1 -p 5433 -U sentinel_admin -W --owner=sentinel_admin --template=$SourceDatabase $database
    if ($LASTEXITCODE -ne 0) { throw 'Copia nao confirmada. Nao encerrar conexoes automaticamente.' }
    $stage='acl_da_copia'
    $restrict=@"
REVOKE ALL ON DATABASE "$database" FROM PUBLIC;
GRANT CONNECT ON DATABASE "$database" TO sentinel_collector;
"@
    $restrict | & $psql -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $database -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) { throw 'ACL da copia nao confirmada.' }
    $stage='ddl_057_somente_copia'
    & $psql -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $database -W -v ON_ERROR_STOP=1 -f $ddl
    if ($LASTEXITCODE -ne 0) { throw 'Schema da copia nao confirmado.' }
    $stage='leitores_e_retencao_sinteticos'
    & $python -B -X utf8 $test --database $database
    if ($LASTEXITCODE -ne 0) { throw 'Ensaio nao confirmado.' }
    Write-Output 'Origem isolada preservada. Dados sinteticos mantidos somente na copia. Producao nao ativada.'
} catch {
    Write-Output ('Ensaio interrompido na etapa: '+$stage)
    if ($database) { Write-Output ('Copia isolada preservada: '+$database) }
    throw 'Envie o retorno sanitizado. Nao repetir automaticamente nem excluir bancos.'
}
