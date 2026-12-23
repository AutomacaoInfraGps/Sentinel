[CmdletBinding()]
param([string]$SourceDatabase, [switch]$SomentePlano)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
if ($SomentePlano) {
    'Conferir o isolado core anterior somente por leitura e criar copia accounts nova.'
    'Aplicar 060 somente na nova copia; ensaiar autenticacoes, bloqueios, validade e leitores.'
    'Usar AD simulado, sem SQLite de producao, notificadores ou reinicio.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or $SourceDatabase -cnotmatch '^sentinel_alertad_v1_core_[0-9]{8}_[0-9]{6}_[0-9]{3}$') {
    throw 'Execute no Rigel com o nome exato do isolado core conferido.'
}
$root='C:\Automacao'
Set-Location -LiteralPath $root
$bin='C:\Program Files\PostgreSQL\18\bin'
$python=Join-Path $root '.venv31410\Scripts\python.exe'
$program=Join-Path $root 'scripts\database\rehearse_alertad_v1_accounts.py'
$ddl=Join-Path $root 'scripts\database\sql\060_alertad_v1_isolated_accounts.sql'
$account=[string](Get-ScheduledTask -TaskName 'AutomacaoWebStartup').Principal.UserId
$sid=if ($account -match '^S-1-') {$account} else {
    ([Security.Principal.NTAccount]::new($account).Translate([Security.Principal.SecurityIdentifier])).Value
}
if ($sid -ne [Security.Principal.WindowsIdentity]::GetCurrent().User.Value) {
    throw 'Execute na mesma conta Windows da web.'
}
foreach ($path in @($python,$program,$ddl)+@('psql.exe','createdb.exe'|ForEach-Object {Join-Path $bin $_})) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {throw 'Dependencia ausente.'}
}
& $python -B -X utf8 -c 'from scripts.database.postgresql_backup import runtime_guard; runtime_guard()'
if ($LASTEXITCODE -ne 0) {throw 'Contexto local nao confirmado.'}
$database='sentinel_alertad_v1_accounts_'+(Get-Date -Format 'yyyyMMdd_HHmmss_fff')
$stage='preflight_core_anterior'
try {
    @'
BEGIN TRANSACTION READ ONLY;
DO $$
BEGIN
    IF current_database() !~ '^sentinel_alertad_v1_core_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR current_user <> 'sentinel_admin' OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/') <> 'E:/Sentinel/PostgreSQL/data'
       OR NOT EXISTS (SELECT 1 FROM operacional.alertad_v1_state WHERE id=1 AND source_schema=7 AND next_source_order>0)
       OR NOT EXISTS (SELECT 1 FROM operacional.alertad_v1_runtime_metadata WHERE key='database_mode' AND value='production')
       OR EXISTS (SELECT 1 FROM operacional.alertad_v1_authentication_events)
       OR EXISTS (SELECT 1 FROM operacional.alertad_v1_monitored_accounts)
       OR EXISTS (SELECT 1 FROM operacional.alertad_v1_account_lockouts)
    THEN RAISE EXCEPTION 'Core de origem inesperado.';
    END IF;
END $$;
COMMIT;
'@ | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $SourceDatabase -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) {throw 'Core anterior nao confirmado.'}
    $stage='nova_copia_accounts'
    & (Join-Path $bin 'createdb.exe') -h 127.0.0.1 -p 5433 -U sentinel_admin -W --owner=sentinel_admin --template=$SourceDatabase $database
    if ($LASTEXITCODE -ne 0) {throw 'Nova copia nao criada.'}
    @"
REVOKE ALL ON DATABASE "$database" FROM PUBLIC;
GRANT CONNECT ON DATABASE "$database" TO sentinel_collector;
"@ | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d postgres -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) {throw 'Restricao de acesso nao confirmada.'}
    $stage='schema_accounts_isolado'
    & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $database -W -v ON_ERROR_STOP=1 -f $ddl
    if ($LASTEXITCODE -ne 0) {throw 'Schema accounts nao confirmado.'}
    $stage='contas_e_leitores_sinteticos'
    & $python -B -X utf8 $program --database $database
    if ($LASTEXITCODE -ne 0) {throw 'Ensaio accounts nao confirmado.'}
    'Contas e leitores ensaiados somente na nova copia; core anterior e producao preservados.'
    Write-Output ('Nova copia sintetica mantida: '+$database)
} catch {
    Write-Output ('Ensaio interrompido na etapa: '+$stage)
    Write-Output ('Nome reservado da nova copia: '+$database)
    throw 'Preserve os isolados. Nao repetir automaticamente; envie somente o retorno sanitizado.'
}
