[CmdletBinding()]
param([switch]$SomentePlano)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($SomentePlano) {
    'Congelar V1 em copia JSON restrita, sem importar worker nem consultar V2.'
    'Criar banco template0 novo e restrito em 5433; modelo 058 permitido somente nele.'
    'Carregar 12 tabelas e contador, conferir RETURNING/SELECT e reverter dados.'
    'Sem ativacao, pausa de tarefas, reenvio ou alteracao de banco existente.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
$root = 'C:\Automacao'
$bin = 'C:\Program Files\PostgreSQL\18\bin'
$backupRoot = 'E:\Sentinel\PostgreSQL\backups'
$python = Join-Path $root '.venv31410\Scripts\python.exe'
$model = Join-Path $root 'scripts\database\rehearse_alertad_v1.py'
$ddl = Join-Path $root 'scripts\database\sql\058_alertad_v1_isolated_model.sql'
function Invoke-Pg {
    param([string]$Tool, [string[]]$Arguments)
    & (Join-Path $bin $Tool) @Arguments
    if ($LASTEXITCODE -ne 0) { throw 'Etapa PostgreSQL nao confirmada.' }
}
foreach ($path in @($python, $model, $ddl) + @('createdb.exe','psql.exe' | ForEach-Object { Join-Path $bin $_ })) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw 'Dependencia ausente.' }
}
foreach ($path in @('E:\Sentinel', 'E:\Sentinel\PostgreSQL', $backupRoot)) {
    $item = Get-Item -LiteralPath $path -Force
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Diretorio restrito ausente ou redirecionado.'
    }
}
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$account = [string](Get-ScheduledTask -TaskName 'AutomacaoWebStartup').Principal.UserId
$sid = if ($account -match '^S-1-') { $account } else {
    ([Security.Principal.NTAccount]::new($account).Translate([Security.Principal.SecurityIdentifier])).Value
}
if ($sid -ne $identity.User.Value) { throw 'Execute na mesma conta Windows da web.' }
$stage = 'copia_restrita'
$database = $null
$folder = $null
try {
    $stamp = Get-Date -Format 'yyyyMMdd_HHmmss_fff'
    $database = 'sentinel_alertad_v1_rehearsal_' + $stamp
    if ($database -cnotmatch '^sentinel_alertad_v1_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$') {
        throw 'Nome isolado invalido.'
    }
    $folder = Join-Path $backupRoot ('alertad-v1-rehearsal-' + $stamp)
    New-Item -ItemType Directory -Path $folder -ErrorAction Stop | Out-Null
    $acl = Get-Acl -LiteralPath $folder
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($allowed in @($identity.User.Value,'S-1-5-18','S-1-5-32-544') | Select-Object -Unique) {
        $rule = [Security.AccessControl.FileSystemAccessRule]::new(
            [Security.Principal.SecurityIdentifier]::new($allowed), 'FullControl',
            'ContainerInherit,ObjectInherit', 'None', 'Allow')
        $acl.AddAccessRule($rule)
    }
    Set-Acl -LiteralPath $folder -AclObject $acl
    $source = Join-Path $folder 'alertad-v1.json'
    & $python -B -X utf8 $model --freeze-to $source
    if ($LASTEXITCODE -ne 0) { throw 'Copia nao confirmada.' }
    $approval = Read-Host 'Confira as contagens. Digite ENSAIAR para carregar somente no novo isolado'
    if ($approval -cne 'ENSAIAR') { throw 'Ensaio nao solicitado.' }
    $stage = 'preflight_instancia'
    @'
BEGIN TRANSACTION READ ONLY;
DO $$
BEGIN
    IF current_database() <> 'postgres' OR current_user <> 'sentinel_admin'
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'), chr(92), '/') <> 'E:/Sentinel/PostgreSQL/data'
       OR NOT pg_has_role(current_user, 'sentinel_owner', 'MEMBER')
    THEN RAISE EXCEPTION 'Instancia inesperada.';
    END IF;
END $$;
COMMIT;
'@ | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d postgres -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) { throw 'Instancia nao confirmada.' }
    $stage = 'novo_banco_isolado'
    Invoke-Pg 'createdb.exe' @('-h','127.0.0.1','-p','5433','-U','sentinel_admin','-W',
        '--template=template0','--encoding=UTF8','--owner=sentinel_admin',$database)
    # No restore of a production dump is needed: this step exercises only the new model.
    @"
REVOKE ALL ON DATABASE "$database" FROM PUBLIC;
GRANT CONNECT ON DATABASE "$database" TO sentinel_collector;
"@ | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d postgres -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) { throw 'Restricao de acesso nao confirmada.' }
    $stage = 'schema_somente_isolado'
    Invoke-Pg 'psql.exe' @('-X','-q','-h','127.0.0.1','-p','5433','-U','sentinel_admin',
        '-d',$database,'-W','-v','ON_ERROR_STOP=1','-f',$ddl)
    $stage = 'carga_e_rollback'
    & $python -B -X utf8 $model --rehearse-db $database --source $source
    if ($LASTEXITCODE -ne 0) { throw 'Ensaio nao confirmado.' }
    'Modelo normalizado conferido; dados revertidos. Runtime SQL ainda nao ativado.'
    'Web e workers V1/V2 preservados; nenhuma entrega executada.'
    Write-Output ('Banco isolado mantido: ' + $database)
    Write-Output ('Copia restrita preservada: ' + $folder)
} catch {
    Write-Output ('Ensaio interrompido na etapa: ' + $stage)
    if ($database) { Write-Output ('Nome reservado do isolado: ' + $database) }
    if ($folder) { Write-Output ('Copia restrita: ' + $folder) }
    throw 'Preserve a copia e o banco isolado. Nao repetir automaticamente; envie somente o retorno sanitizado.'
}
