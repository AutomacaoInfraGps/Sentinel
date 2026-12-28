[CmdletBinding()]
param([switch]$SomentePlano)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
if ($SomentePlano) {
    'Conferir somente metadados dos quatro bancos V2 configurados, sem varrer historico.'
    'Criar novo isolado template0; aplicar 063 apenas nele; ensaiar COPY/releitura integral com fixtures.'
    'Reverter dados sinteticos; preservar V1 SQL, V2 ativo, fontes e tarefas.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL') {throw 'Execute no Rigel.'}
Set-Location -LiteralPath 'C:\Automacao'
$python='C:\Automacao\.venv31410\Scripts\python.exe'
$bin='C:\Program Files\PostgreSQL\18\bin'
function Sid([string]$Account) {
    if ($Account -match '^S-1-') {return $Account}
    return ([Security.Principal.NTAccount]::new($Account).Translate([Security.Principal.SecurityIdentifier])).Value
}
$webSid=Sid ([string](Get-ScheduledTask -TaskName 'AutomacaoWebStartup').Principal.UserId)
if ($webSid -ne [Security.Principal.WindowsIdentity]::GetCurrent().User.Value) {throw 'Execute na conta Windows da web.'}
$tasks=@()
foreach ($task in @(Get-ScheduledTask -ErrorAction Stop)) {
    $actions=@($task.Actions|Where-Object {$_.PSObject.Properties['Execute'] -and $_.PSObject.Properties['Arguments']})
    $text=$task.TaskName+' '+(($actions|ForEach-Object {$_.Execute+' '+$_.Arguments}) -join ' ')
    if ($text -notmatch '(?i)alertad[_-]v2|run_hml') {continue}
    $same=$false
    try {$same=(Sid ([string]$task.Principal.UserId)) -eq $webSid} catch {}
    $tasks += [ordered]@{enabled=[bool]$task.Settings.Enabled;running=($task.State -eq 'Running');account_matches_web=$same;
        actions=@($actions|ForEach-Object {'"'+$_.Execute+'" '+$_.Arguments})}
}
$processes=@()
$processQuery=$false
try {
    $processes=@(Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" -ErrorAction Stop|
        Where-Object {$_.CommandLine -match '(?i)run_hml\.py'}|ForEach-Object {[string]$_.CommandLine})
    $processQuery=$true
} catch {}
$inventory=[ordered]@{tasks=@($tasks);processes=@($processes);process_query_ok=$processQuery}
$OutputEncoding=[Text.UTF8Encoding]::new($false)
$inventory|ConvertTo-Json -Depth 6 -Compress|
    & $python -B -X utf8 '.\scripts\database\audit_alertad_v2_model.py'
if ($LASTEXITCODE -ne 0) {throw 'Modelo da origem V2 nao confirmado. Envie o retorno; nenhum isolado foi criado.'}
$database='sentinel_alertad_v2_model_'+(Get-Date -Format 'yyyyMMdd_HHmmss_fff')
$stage='preflight_instancia'
try {
    & $python -B -X utf8 -c 'from scripts.database.postgresql_backup import runtime_guard; runtime_guard()'
    if ($LASTEXITCODE -ne 0) {throw 'Contexto nao confirmado.'}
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
    $stage='novo_isolado'
    & (Join-Path $bin 'createdb.exe') -h 127.0.0.1 -p 5433 -U sentinel_admin -W --template=template0 --encoding=UTF8 --owner=sentinel_admin $database
    if ($LASTEXITCODE -ne 0) {throw 'Isolado nao criado.'}
    @"
REVOKE ALL ON DATABASE "$database" FROM PUBLIC;
GRANT CONNECT ON DATABASE "$database" TO sentinel_collector;
"@ | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d postgres -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) {throw 'Restricao nao confirmada.'}
    $stage='schema_063'
    & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $database -W -v ON_ERROR_STOP=1 -f 'C:\Automacao\scripts\database\sql\063_alertad_v2_isolated_model.sql'
    if ($LASTEXITCODE -ne 0) {throw 'Modelo SQL nao confirmado.'}
    $stage='transporte_streaming_sintetico'
    & $python -B -X utf8 '.\scripts\database\rehearse_alertad_v2_model.py' --database $database
    if ($LASTEXITCODE -ne 0) {throw 'Transporte isolado nao confirmado.'}
    'Modelo V2 conferido; dados sinteticos revertidos. V1 SQL e V2 ativo preservados.'
    Write-Output ('Novo isolado mantido: '+$database)
} catch {
    Write-Output ('Ensaio interrompido na etapa: '+$stage)
    Write-Output ('Nome reservado do isolado: '+$database)
    throw 'Preserve fontes, tarefas e isolados. Envie o retorno; nao repetir automaticamente.'
}
