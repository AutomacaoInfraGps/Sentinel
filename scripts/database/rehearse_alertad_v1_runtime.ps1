[CmdletBinding()]
param([string]$SourceDatabase,[switch]$SomentePlano)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
if ($SomentePlano) {
    'Conferir o modelo 058 vazio somente por leitura; criar copia runtime nova.'
    'Aplicar 059/060/061 so na copia. Ensaiar worker, outro processo, perda de lock e web.'
    'Enviar apenas dados sinteticos a notificadores falsos; producao e V2 preservados.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or $SourceDatabase -cnotmatch '^sentinel_alertad_v1_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$') {
    throw 'Execute no Rigel com o nome exato do modelo 058 vazio preservado.'
}
$root='C:\Automacao'
Set-Location -LiteralPath $root
$bin='C:\Program Files\PostgreSQL\18\bin'
$python=Join-Path $root '.venv31410\Scripts\python.exe'
$program=Join-Path $root 'scripts\database\rehearse_alertad_v1_runtime.py'
$ddls=@('059_alertad_v1_isolated_core.sql','060_alertad_v1_isolated_accounts.sql','061_alertad_v1_isolated_worker.sql') |
    ForEach-Object {Join-Path $root ('scripts\database\sql\'+$_)}
function Resolve-Sid([string]$Account) {
    if ($Account -match '^S-1-') {return $Account}
    return ([Security.Principal.NTAccount]::new($Account).Translate([Security.Principal.SecurityIdentifier])).Value
}
$webSid=Resolve-Sid ([string](Get-ScheduledTask -TaskName 'AutomacaoWebStartup').Principal.UserId)
if ($webSid -ne [Security.Principal.WindowsIdentity]::GetCurrent().User.Value) {
    throw 'Execute na mesma conta Windows da web.'
}
foreach ($path in @($python,$program)+$ddls+@('psql.exe','createdb.exe'|ForEach-Object {Join-Path $bin $_})) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {throw 'Dependencia ausente.'}
}
& $python -B -X utf8 -c 'from scripts.database.postgresql_backup import runtime_guard; runtime_guard()'
if ($LASTEXITCODE -ne 0) {throw 'Contexto local nao confirmado.'}
# Read-only task hints. Arguments are never executed or exported.
try {
    $tasks=@()
    foreach ($task in @(Get-ScheduledTask -ErrorAction Stop)) {
        $text=$task.TaskName+' '+(($task.Actions|ForEach-Object {$_.Execute+' '+$_.Arguments}) -join ' ')
        if ($text -notmatch '(?i)alertad') {continue}
        $version='nao_identificada'
        if ($text -match '(?i)alertad[_-]v2|alertad-test[\\/]v2') {$version='v2'}
        elseif ($text -match '(?i)alertad[_-]v1|alertad-production') {$version='v1'}
        $same=$null
        try {$same=(Resolve-Sid ([string]$task.Principal.UserId)) -eq $webSid} catch {}
        $tasks += [ordered]@{versao_indicada=$version;habilitada=[bool]$task.Settings.Enabled;
            executando=($task.State -eq 'Running');conta_confere_com_web=$same;
            comando_menciona_modulo_v1_no_repositorio=($text.IndexOf(($root+'\services\alertad_v1'),[StringComparison]::OrdinalIgnoreCase) -ge 0)}
    }
    [ordered]@{modo='indicios_deployment_alertad_somente_leitura';consulta_confirmada=$true;
        tarefas=@($tasks);modulos_interpretadores_e_ambiente_efetivos_nao_comprovados=$true;
        tarefas_alteradas=$false;contas_comandos_e_caminhos_exportados=$false}|ConvertTo-Json -Depth 5
} catch {
    [ordered]@{modo='indicios_deployment_alertad_somente_leitura';consulta_confirmada=$false;tarefas_alteradas=$false}|ConvertTo-Json
}
$database='sentinel_alertad_v1_runtime_'+(Get-Date -Format 'yyyyMMdd_HHmmss_fff')
$stage='preflight_modelo_vazio'
try {
    @'
BEGIN TRANSACTION READ ONLY;
DO $$
DECLARE table_name text; total bigint;
BEGIN
    IF current_database() !~ '^sentinel_alertad_v1_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR current_user <> 'sentinel_admin' OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/') <> 'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Modelo isolado inesperado.'; END IF;
    FOREACH table_name IN ARRAY ARRAY['state','events','deliveries','event_identity_aliases',
        'collection_checkpoints','operational_occurrences','runtime_metadata','monitored_accounts',
        'authentication_events','authentication_state','account_alerts','account_lockouts','lockout_history']
    LOOP
        EXECUTE format('SELECT count(*) FROM operacional.%I','alertad_v1_'||table_name) INTO total;
        IF total<>0 THEN RAISE EXCEPTION 'Modelo isolado nao esta vazio.'; END IF;
    END LOOP;
END $$;
COMMIT;
'@ | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $SourceDatabase -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) {throw 'Modelo isolado nao confirmado.'}
    $stage='criacao_runtime_novo'
    & (Join-Path $bin 'createdb.exe') -h 127.0.0.1 -p 5433 -U sentinel_admin -W --owner=sentinel_admin --template=$SourceDatabase $database
    if ($LASTEXITCODE -ne 0) {throw 'Nova copia nao criada.'}
    @"
REVOKE ALL ON DATABASE "$database" FROM PUBLIC;
GRANT CONNECT ON DATABASE "$database" TO sentinel_collector;
"@ | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d postgres -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) {throw 'Restricao de acesso nao confirmada.'}
    $stage='schemas_so_runtime_novo'
    foreach ($ddl in $ddls) {
        & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $database -W -v ON_ERROR_STOP=1 -f $ddl
        if ($LASTEXITCODE -ne 0) {throw 'Schema isolado nao confirmado.'}
    }
    $stage='worker_web_sinteticos'
    & $python -B -X utf8 $program --database $database
    if ($LASTEXITCODE -ne 0) {throw 'Worker/web isolados nao confirmados.'}
    'Worker e web ensaiados somente na nova copia; modelo vazio e isolados anteriores preservados.'
    Write-Output ('Nova copia sintetica mantida: '+$database)
} catch {
    Write-Output ('Ensaio interrompido na etapa: '+$stage)
    Write-Output ('Nome reservado da nova copia: '+$database)
    throw 'Preserve os isolados. Nao repetir automaticamente; envie somente o retorno sanitizado.'
}
