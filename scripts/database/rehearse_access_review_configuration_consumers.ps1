[CmdletBinding()]
param([switch]$SomentePlano,[string]$Database)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($SomentePlano) {
    Write-Output 'Aplica 055 somente no banco isolado vazio do ensaio 054.'
    Write-Output 'Testa leitores, configuracao fixa por execucao, retry, remontagem e disputa de conexoes.'
    Write-Output 'Dados sinteticos ficam somente no isolado; web, PAD, cofre das ferramentas e tarefas nao sao alterados.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or
    ($env:SENTINEL_RUNTIME_MODE -and $env:SENTINEL_RUNTIME_MODE -ne 'production')) {
    throw 'Execute somente no Rigel de producao.'
}
if ($Database -cnotmatch '^sentinel_access_review_config_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$') {
    throw 'Informe somente o banco isolado do ensaio 054.'
}
$root = 'C:\Automacao'
$python = Join-Path $root '.venv31410\Scripts\python.exe'
$psql = 'C:\Program Files\PostgreSQL\18\bin\psql.exe'
$ddl = Join-Path $root 'scripts\database\sql\055_access_review_execution_configuration.sql'
$provenance = Join-Path $root 'scripts\database\sql\056_access_review_configuration_provenance.sql'
$test = Join-Path $root 'scripts\database\rehearse_access_review_configuration_consumers.py'
foreach ($path in @($python,$psql,$ddl,$provenance,$test)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw 'Dependencia ausente.' }
}
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$taskUser = (Get-ScheduledTask -TaskName 'AutomacaoWebStartup').Principal.UserId
if ($taskUser -match '^S-1-') {
    $taskSid = [Security.Principal.SecurityIdentifier]::new($taskUser)
} else {
    $taskSid = [Security.Principal.NTAccount]::new($taskUser).Translate([Security.Principal.SecurityIdentifier])
}
if ($identity.User.Value -ne $taskSid.Value) { throw 'Execute na mesma conta Windows da tarefa web.' }
$stage = 'preflight_isolado'
try {
    $preflight = @'
BEGIN TRANSACTION READ ONLY;
DO $$
BEGIN
    IF current_database() !~ '^sentinel_access_review_config_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR current_user <> 'sentinel_admin' OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/') <> 'E:/Sentinel/PostgreSQL/data'
       OR NOT pg_has_role(current_user,'sentinel_owner','MEMBER')
       OR to_regclass('operacional.access_review_configuration_runtime') IS NULL
       OR to_regclass('operacional.access_review_execution_configuration') IS NOT NULL
    THEN RAISE EXCEPTION 'Contexto isolado inesperado.';
    END IF;
    IF EXISTS (SELECT 1 FROM operacional.access_review_configuration_runtime)
    THEN RAISE EXCEPTION 'Autoridade isolada ja preenchida. Preservar estado.';
    END IF;
END $$;
COMMIT;
'@
    $preflight | & $psql -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $Database -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) { throw 'Preflight nao confirmado.' }
    $stage = 'ddl_055_somente_isolado'
    & $psql -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $Database -W -v ON_ERROR_STOP=1 -f $ddl
    if ($LASTEXITCODE -ne 0) { throw 'Schema isolado nao confirmado.' }
    $stage = 'ddl_056_somente_isolado'
    & $psql -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $Database -W -v ON_ERROR_STOP=1 -f $provenance
    if ($LASTEXITCODE -ne 0) { throw 'Proveniencia isolada nao confirmada.' }
    $stage = 'consumidores_sql_isolado'
    & $python -B -X utf8 $test --database $Database
    if ($LASTEXITCODE -ne 0) { throw 'Ensaio nao confirmado.' }
    Write-Output 'Dados sinteticos preservados somente no banco isolado. Producao nao ativada; web e PAD nao foram reiniciados.'
} catch {
    Write-Output ('Ensaio interrompido na etapa: ' + $stage)
    Write-Output ('Banco isolado preservado: ' + $Database)
    throw 'Envie somente etapa e retorno sanitizado. Nao repetir nem ativar automaticamente.'
}
