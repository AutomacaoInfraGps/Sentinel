[CmdletBinding()]
param(
    [switch]$SomentePlano,
    [switch]$RetomarCargaConfirmada,
    [string]$BackupDirectory
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($SomentePlano) {
    Write-Output 'Exige ensaio isolado aprovado e outros escritores pausados.'
    Write-Output 'Backup restrito; 039; desabilitar tarefa e parar web; carga e conferencia SQL.'
    Write-Output 'Criar flags exclusivas; retirar JSON para backup restrito; iniciar web SQL e conferir HTTP.'
    Write-Output 'Commit incerto: manter tarefa desabilitada. Nunca voltar automaticamente ao JSON.'
    Write-Output 'RetomarCargaConfirmada: somente conferencia da carga existente e ativacao; sem DDL ou nova carga.'
    return
}

if ($env:COMPUTERNAME -ne 'RIGEL' -or
    ($env:SENTINEL_RUNTIME_MODE -and $env:SENTINEL_RUNTIME_MODE -ne 'production')) {
    throw 'Execute somente no Rigel de producao.'
}
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Abra PowerShell como administrador, na mesma conta Windows da tarefa web.'
}
$task = Get-ScheduledTask -TaskName 'AutomacaoWebStartup'
$taskUser = $task.Principal.UserId
$taskSid = if ($taskUser -match '^S-1-') {
    [Security.Principal.SecurityIdentifier]::new($taskUser)
} else {
    [Security.Principal.NTAccount]::new($taskUser).Translate([Security.Principal.SecurityIdentifier])
}
$expectedTaskEnabled = -not $RetomarCargaConfirmada
if ($identity.User.Value -ne $taskSid.Value -or [bool]$task.Settings.Enabled -ne $expectedTaskEnabled) {
    throw 'Conta diferente da tarefa ou estado inesperado da tarefa. Nao iniciar corte.'
}

$root = 'C:\Automacao'
$bin = 'C:\Program Files\PostgreSQL\18\bin'
$backupRoot = 'E:\Sentinel\PostgreSQL\backups'
$python = Join-Path $root '.venv31410\Scripts\python.exe'
$migration = Join-Path $root 'scripts\database\migrate_regional_structure.py'
$ddl = Join-Path $root 'scripts\database\sql\039_regional_structure_repository.sql'
$service = Join-Path $root 'servico_web.ps1'
$source = Join-Path $root 'estrutura_regionais.json'
$instance = Join-Path $root 'instance'
$config = Join-Path $instance 'regional-structure-storage.json'
$required = Join-Path $instance 'regional-structure-sql-only.json'

function Invoke-Pg {
    param([string]$Tool, [string[]]$Arguments)
    & (Join-Path $bin $Tool) @Arguments
    if ($LASTEXITCODE -ne 0) { throw ('Etapa PostgreSQL falhou: ' + $Tool) }
}

function Invoke-Migration {
    param([string[]]$Arguments)
    $output = & $python -B -X utf8 $migration @Arguments
    $status = $LASTEXITCODE
    $output | Write-Host
    if ($status -ne 0) { throw 'Operacao regional nao confirmada.' }
    return (($output -join "`n") | ConvertFrom-Json)
}

function Write-NewFlag {
    param([string]$Path, [string]$Content)
    if (-not [IO.Path]::IsPathRooted($Path)) { throw 'Flag precisa de caminho absoluto.' }
    $bytes = [Text.Encoding]::ASCII.GetBytes($Content)
    $stream = [IO.File]::Open($Path, [IO.FileMode]::CreateNew,
        [IO.FileAccess]::Write, [IO.FileShare]::None)
    try {
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush($true)
    } finally { $stream.Dispose() }
}

foreach ($path in @($python, $migration, $ddl, $service, $source) + @(
    'pg_dump.exe', 'pg_restore.exe', 'psql.exe' | ForEach-Object { Join-Path $bin $_ })) {
    $item = Get-Item -LiteralPath $path -Force
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Dependencia ausente ou redirecionada. Corte cancelado.'
    }
}
foreach ($path in @('C:\Automacao', $instance, 'E:\Sentinel', 'E:\Sentinel\PostgreSQL', $backupRoot)) {
    $item = Get-Item -LiteralPath $path -Force
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Diretorio ausente ou redirecionado. Corte cancelado.'
    }
}
if ((Test-Path -LiteralPath $config) -or (Test-Path -LiteralPath $required)) {
    throw 'Flags ja existem. Nao repetir ativacao nem sobrescrever arquivos.'
}

Set-Location -LiteralPath $root
$null = Invoke-Migration @()
$confirmation = if ($RetomarCargaConfirmada) { 'RETOMAR SQL' } else { 'ATIVAR SQL' }
if ((Read-Host ('Ensaio aprovado e outros escritores pausados? Digite ' + $confirmation)) -cne $confirmation) {
    throw 'Cancelado. Nenhuma alteracao executada.'
}

$stage = 'preflight_sql'
$loadAttempted = [bool]$RetomarCargaConfirmada
$sqlSelected = $false
$taskDisabled = [bool]$RetomarCargaConfirmada
$folder = $null
try {
    if ($RetomarCargaConfirmada) {
        $stage = 'validacao_retomada'
        if (-not [IO.Path]::IsPathRooted($BackupDirectory)) { throw 'Backup absoluto obrigatorio.' }
        $item = Get-Item -LiteralPath $BackupDirectory -Force
        if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            $item.Parent.FullName -ne $backupRoot -or
            $item.Name -cnotmatch '^regional-cutover-[0-9]{8}_[0-9]{6}_[0-9]{3}$') {
            throw 'Pasta da carga anterior invalida.'
        }
        $folder = $item.FullName
        $frozen = Join-Path $folder 'estrutura-regionais-antes-corte.json'
        $retired = Join-Path $folder 'estrutura-regionais-retirado.json'
        $dump = Join-Path $folder 'sentinel.dump'
        foreach ($file in @($frozen, $dump)) {
            $saved = Get-Item -LiteralPath $file -Force
            if ($saved.PSIsContainer -or $saved.Length -le 0 -or
                ($saved.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Copia anterior invalida.' }
        }
        if (Test-Path -LiteralPath $retired) { throw 'Retirada anterior ja iniciada. Conferencia manual necessaria.' }
        $stoppedProbe = @'
import json, sys
from scripts.database.migrate_vm_runtime import require_stopped_web
try:
    require_stopped_web()
    print('{"parada_web_confirmada": true}')
except Exception:
    print('{"parada_web_confirmada": false}')
    sys.exit(1)
'@
        $stoppedProbe | & $python -B -X utf8 -
        if ($LASTEXITCODE -ne 0) { throw 'Parada web nao confirmada para retomada.' }
    } else {
    $sql = @'
BEGIN TRANSACTION READ ONLY;
DO $$
BEGIN
    IF current_database() <> 'sentinel' OR current_user <> 'sentinel_admin'
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'), chr(92), '/') <> 'E:/Sentinel/PostgreSQL/data'
       OR to_regclass('operacional.estrutura_regional_runtime') IS NOT NULL
    THEN RAISE EXCEPTION 'Contexto inesperado. Nao repetir ativacao.';
    END IF;
END $$;
COMMIT;
'@
    $sql | & (Join-Path $bin 'psql.exe') -X -q -h 127.0.0.1 -p 5433 `
        -U sentinel_admin -d sentinel -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) { throw 'Preflight SQL nao confirmado.' }

    $stage = 'backup'
    $folder = Join-Path $backupRoot ('regional-cutover-' + (Get-Date -Format 'yyyyMMdd_HHmmss_fff'))
    New-Item -ItemType Directory -Path $folder -ErrorAction Stop | Out-Null
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($sid in @($identity.User.Value, 'S-1-5-18', 'S-1-5-32-544') | Select-Object -Unique) {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            [Security.Principal.SecurityIdentifier]::new($sid), 'FullControl',
            'ContainerInherit,ObjectInherit', 'None', 'Allow'))
    }
    Set-Acl -LiteralPath $folder -AclObject $acl
    $dump = Join-Path $folder 'sentinel.dump'
    $frozen = Join-Path $folder 'estrutura-regionais-antes-corte.json'
    $retired = Join-Path $folder 'estrutura-regionais-retirado.json'
    Invoke-Pg 'pg_dump.exe' @('-h', '127.0.0.1', '-p', '5433', '-U', 'sentinel_admin',
        '-W', '-Fc', '--file', $dump, 'sentinel')
    if ((Get-Item -LiteralPath $dump).Length -le 0) { throw 'Backup vazio.' }
    & (Join-Path $bin 'pg_restore.exe') --list $dump | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Catalogo do backup ilegivel.' }

    $stage = 'ddl_039'
    Invoke-Pg 'psql.exe' @('-X', '-q', '-h', '127.0.0.1', '-p', '5433', '-U',
        'sentinel_admin', '-d', 'sentinel', '-W', '-v', 'ON_ERROR_STOP=1', '-f', $ddl)

    $stage = 'parada_web'
    Disable-ScheduledTask -TaskName 'AutomacaoWebStartup' -ErrorAction Stop | Out-Null
    $taskDisabled = $true
    & $service -Action stop -ProjectDir $root -Port 5000
    # The migration independently checks listeners and Windows web/monitor processes.
    Copy-Item -LiteralPath $source -Destination $frozen -ErrorAction Stop
    }
    $simulation = Invoke-Migration @('--source', $frozen)
    if ($simulation.modo -ne 'simulacao_sem_banco' -or
        $simulation.digest_carga -cnotmatch '^[0-9a-f]{64}$') { throw 'Simulacao invalida.' }
    $sourceHash = (Get-FileHash -LiteralPath $frozen -Algorithm SHA256).Hash
    if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ne $sourceHash) {
        throw 'Origem alterada depois da parada.'
    }

    if (-not $RetomarCargaConfirmada) {
        $stage = 'carga_sql'
        $loadAttempted = $true
        $load = Invoke-Migration @('--apply', '--expected-digest', $simulation.digest_carga,
            '--writers-stopped', '--runtime-account-confirmed')
        if ($load.modo -ne 'carga_sql_confirmada' -or -not $load.commit_executado) {
            throw 'Commit nao confirmado.'
        }
    }
    $stage = 'conferencia_sql'
    $checked = Invoke-Migration @('--check-database', '--verify-source')
    if ($checked.revisao -ne 1 -or $checked.digest_carga -ne $simulation.digest_carga -or
        -not $checked.cadastro_sql_confere -or -not $checked.conteudo_integral_confere_com_origem) {
        throw 'Conteudo SQL divergente.'
    }
    if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ne $sourceHash) {
        throw 'Escritor alterou o JSON durante a carga. Nao ativar automaticamente.'
    }

    $stage = 'selecao_backend'
    Write-NewFlag $required '{"version":1}'
    Write-NewFlag $config '{"backend":"postgresql"}'
    $probe = @'
import json, sys
from services.regional_structure_storage import enabled
try:
    if not enabled():
        raise RuntimeError()
    print(json.dumps({"backend_regional": "postgresql_exclusivo", "fallback_json": False}))
except Exception:
    print('{"selecao_sql_confirmada": false}')
    sys.exit(1)
'@
    $probe | & $python -B -X utf8 -
    if ($LASTEXITCODE -ne 0) { throw 'Selecao SQL nao confirmada.' }
    $sqlSelected = $true

    $stage = 'retirada_json'
    $resolvedFolder = (Get-Item -LiteralPath $folder).FullName
    if (-not $resolvedFolder.StartsWith($backupRoot + '\', [StringComparison]::OrdinalIgnoreCase) -or
        [IO.Path]::GetDirectoryName($retired) -ne $resolvedFolder) {
        throw 'Destino de retirada divergente.'
    }
    if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ne $sourceHash) {
        throw 'Origem alterada antes da retirada.'
    }
    Move-Item -LiteralPath $source -Destination $retired -ErrorAction Stop
    if ((Test-Path -LiteralPath $source) -or
        (Get-FileHash -LiteralPath $retired -Algorithm SHA256).Hash -ne $sourceHash) {
        throw 'Retirada do JSON nao confirmada.'
    }

    $stage = 'reinicio_sql'
    Enable-ScheduledTask -TaskName 'AutomacaoWebStartup' -ErrorAction Stop | Out-Null
    $taskDisabled = $false
    & $service -Action start -ProjectDir $root -Port 5000
    $healthy = $false
    $limit = (Get-Date).AddSeconds(120)
    while ((Get-Date) -lt $limit) {
        try {
            $response = Invoke-WebRequest 'http://127.0.0.1:5000/healthz' -UseBasicParsing -TimeoutSec 3
            if ($response.StatusCode -eq 200) { $healthy = $true; break }
        } catch {}
        Start-Sleep -Seconds 5
    }
    if (-not $healthy) { throw 'Healthcheck nao confirmado. Backend SQL preservado.' }
    $stage = 'conferencia_final'
    $null = Invoke-Migration @('--check-database')
    Write-Output 'Corte regional SQL confirmado. HTTP 200; JSON fora do caminho operacional.'
    Write-Output ('Backup restrito: ' + $folder)
    Write-Output 'CRUD pelo navegador ainda precisa de conferencia. Nao repetir carga nem remover flags.'
} catch {
    Write-Output ('Corte interrompido na etapa: ' + $stage)
    if ($folder) { Write-Output ('Backup/preparacao: ' + $folder) }
    if ($taskDisabled -and -not $loadAttempted) {
        # No authoritative load was attempted: the untouched legacy backend can restart.
        try {
            Enable-ScheduledTask -TaskName 'AutomacaoWebStartup' -ErrorAction Stop | Out-Null
            & $service -Action start -ProjectDir $root -Port 5000
            Write-Output 'Carga nao tentada; reinicio do backend legado solicitado.'
        } catch { Write-Output 'Reinicio anterior a carga nao confirmado.' }
    } elseif ($loadAttempted -and -not $sqlSelected) {
        Write-Output 'Nao reinicie escritores: commit pode existir. Tarefa mantida desabilitada para conferencia.'
    } else {
        Write-Output 'Nao remover flags, restaurar JSON ou repetir a carga. Preserve o backend selecionado.'
    }
    throw 'Envie somente a etapa e o retorno sanitizado, sem dados ou senhas. Nao repetir automaticamente.'
}
