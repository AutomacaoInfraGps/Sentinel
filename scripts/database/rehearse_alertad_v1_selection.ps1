[CmdletBinding()]
param([switch]$SomentePlano)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
if ($SomentePlano) {
    'Criar novo isolado template0 e aplicar o DDL final 062 somente nele.'
    'Ensaiar carga, selecao temporaria, launcher SQL e leitores web automaticos.'
    'Sem carga de origem real, marcadores de producao, reinicio ou envio real.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL') {throw 'Execute no Rigel.'}
Set-Location -LiteralPath 'C:\Automacao'
$python='C:\Automacao\.venv31410\Scripts\python.exe'
$bin='C:\Program Files\PostgreSQL\18\bin'
$account=[string](Get-ScheduledTask -TaskName 'AutomacaoWebStartup').Principal.UserId
$sid=if ($account -match '^S-1-') {$account} else {
    ([Security.Principal.NTAccount]::new($account).Translate([Security.Principal.SecurityIdentifier])).Value
}
if ($sid -ne [Security.Principal.WindowsIdentity]::GetCurrent().User.Value) {throw 'Execute na conta Windows da web.'}
& $python -B -X utf8 -c 'from scripts.database.postgresql_backup import runtime_guard; from services.alertad_v1_storage import selection; runtime_guard(); assert selection() is None'
if ($LASTEXITCODE -ne 0) {throw 'Contexto ou selecao existente divergente.'}
$database='sentinel_alertad_v1_selection_'+(Get-Date -Format 'yyyyMMdd_HHmmss_fff')
$stage='preflight_instancia'
try {
    @'
BEGIN TRANSACTION READ ONLY;
DO $$
BEGIN
    IF current_database()<>'postgres' OR current_user<>'sentinel_admin'
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/')<>'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Instancia Sentinel divergente.'; END IF;
END $$;
COMMIT;
'@ | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d postgres -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) {throw 'Instancia nao confirmada.'}
    $stage='criacao_isolado'
    & (Join-Path $bin 'createdb.exe') -h 127.0.0.1 -p 5433 -U sentinel_admin -W --template=template0 --encoding=UTF8 --owner=sentinel_admin $database
    if ($LASTEXITCODE -ne 0) {throw 'Isolado nao criado.'}
    @"
REVOKE ALL ON DATABASE "$database" FROM PUBLIC;
GRANT CONNECT ON DATABASE "$database" TO sentinel_collector;
"@ | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d postgres -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) {throw 'Restricao de acesso nao confirmada.'}
    $stage='schema_final_no_isolado'
    & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $database -W -v ON_ERROR_STOP=1 -f 'C:\Automacao\scripts\database\sql\062_alertad_v1_cutover.sql'
    if ($LASTEXITCODE -ne 0) {throw 'Schema isolado nao confirmado.'}
    $stage='selecao_e_carga_isoladas'
    & $python -B -X utf8 'C:\Automacao\scripts\database\rehearse_alertad_v1_selection.py' --database $database
    if ($LASTEXITCODE -ne 0) {throw 'Selecao isolada nao confirmada.'}
    'Selecao e carga final ensaiadas somente no isolado; producao permanece na selecao anterior.'
    Write-Output ('Novo isolado mantido: '+$database)
} catch {
    Write-Output ('Ensaio interrompido na etapa: '+$stage)
    Write-Output ('Nome reservado do isolado: '+$database)
    throw 'Preserve os isolados e a selecao; envie retorno sanitizado. Nao repetir automaticamente.'
}
