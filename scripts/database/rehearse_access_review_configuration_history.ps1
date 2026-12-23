[CmdletBinding()]
param([switch]$SomentePlano,[string]$Database)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($SomentePlano) {
    Write-Output 'Copia restrita das configuracoes historicas; ausencia permanece desconhecida.'
    Write-Output 'Aplica 056 somente no isolado anterior e ensaia carga revertida, preservando seus dados.'
    Write-Output 'Nao ativa producao, nao reinicia web/PAD e nao executa jobs.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or
    ($env:SENTINEL_RUNTIME_MODE -and $env:SENTINEL_RUNTIME_MODE -ne 'production')) {
    throw 'Execute somente no Rigel de producao.'
}
if ($Database -cnotmatch '^sentinel_access_review_config_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$') {
    throw 'Informe somente o banco isolado anterior.'
}
$root = 'C:\Automacao'
$python = Join-Path $root '.venv31410\Scripts\python.exe'
$psql = 'C:\Program Files\PostgreSQL\18\bin\psql.exe'
$ddl = Join-Path $root 'scripts\database\sql\056_access_review_configuration_provenance.sql'
$test = Join-Path $root 'scripts\database\rehearse_access_review_configuration_history.py'
$backupRoot = 'E:\Sentinel\PostgreSQL\backups'
foreach ($path in @($python,$psql,$ddl,$test)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw 'Dependencia ausente.' }
}
foreach ($path in @('E:\Sentinel','E:\Sentinel\PostgreSQL',$backupRoot)) {
    $item = Get-Item -LiteralPath $path -Force
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Pasta de backup ausente ou redirecionada.'
    }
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
       OR to_regclass('operacional.access_review_execution_configuration') IS NULL
    THEN RAISE EXCEPTION 'Contexto isolado inesperado; preservar estado.';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM operacional.access_review_configuration_runtime WHERE id=1 AND revisao=2)
       OR (SELECT count(*) FROM operacional.access_review_execution_configuration) <> 3
    THEN RAISE EXCEPTION 'Checkpoint dos consumidores divergente; preservar estado.';
    END IF;
END $$;
COMMIT;
SELECT EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_schema='operacional' AND table_name='access_review_execution_configuration'
               AND column_name='origem_tipo');
'@
    $schemaStatus = @($preflight | & $psql -X -q -t -A -h 127.0.0.1 -p 5433 -U sentinel_admin -d $Database -W -v ON_ERROR_STOP=1 -f -)
    if ($LASTEXITCODE -ne 0) { throw 'Preflight nao confirmado.' }
    $stage = 'copia_restrita'
    $stamp = Get-Date -Format 'yyyyMMdd_HHmmss_fff'
    $folder = Join-Path $backupRoot ('access-review-config-history-' + $stamp)
    New-Item -ItemType Directory -Path $folder -ErrorAction Stop | Out-Null
    $acl = Get-Acl -LiteralPath $folder
    $acl.SetAccessRuleProtection($true,$false)
    foreach ($sid in @($identity.User.Value,'S-1-5-18','S-1-5-32-544') | Select-Object -Unique) {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            [Security.Principal.SecurityIdentifier]::new($sid),'FullControl',
            'ContainerInherit,ObjectInherit','None','Allow'))
    }
    Set-Acl -LiteralPath $folder -AclObject $acl
    $frozen = Join-Path $folder 'configuracoes-historicas.json'
    & $python -B -X utf8 $test --freeze-to $frozen
    if ($LASTEXITCODE -ne 0) { throw 'Copia nao confirmada.' }
    if ((Read-Host 'Confira as contagens. Digite ENSAIAR para testar somente no isolado') -cne 'ENSAIAR') {
        throw 'Ensaio nao confirmado.'
    }
    if (($schemaStatus -join '').Trim() -ceq 'f') {
        $stage = 'ddl_056_somente_isolado'
        & $psql -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $Database -W -v ON_ERROR_STOP=1 -f $ddl
        if ($LASTEXITCODE -ne 0) { throw 'Schema isolado nao confirmado.' }
    } elseif (($schemaStatus -join '').Trim() -cne 't') { throw 'Estado do schema nao confirmado.' }
    $stage = 'carga_historica_revertida'
    & $python -B -X utf8 $test --rehearse-db $Database --source $frozen
    if ($LASTEXITCODE -ne 0) { throw 'Ensaio nao confirmado.' }
    Write-Output 'Carga historica revertida; dados anteriores e copia restrita preservados. Producao nao ativada.'
    Write-Output ('Copia restrita: ' + $folder)
} catch {
    Write-Output ('Ensaio interrompido na etapa: ' + $stage)
    throw 'Preserve copia e banco isolado. Envie retorno sanitizado; nao repetir automaticamente.'
}
