[CmdletBinding()]
param([switch]$SomentePlano, [switch]$Retomar, [string]$BackupDirectory,
      [string]$ReviewedSource, [string]$ExpectedDigest)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($SomentePlano) {
    Write-Output 'Confere copia revisada integral, conta da web e destino SQL antes de alterar.'
    Write-Output 'Backup atual; pausa web; congela origem; schema 053; carga e releitura integral.'
    Write-Output 'Seleciona SQL exclusivo e reinicia web. Nao altera AD nem apaga fontes.'
    Write-Output 'Retomar apenas confere carga existente; nunca repete INSERT automaticamente.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or
    ($env:SENTINEL_RUNTIME_MODE -and $env:SENTINEL_RUNTIME_MODE -ne 'production')) {
    throw 'Execute somente no Rigel de producao.'
}
if ($ExpectedDigest -cnotmatch '^[0-9a-f]{64}$') { throw 'Digest revisado obrigatorio.' }
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Abra PowerShell elevado na mesma conta Windows da tarefa web.'
}
$task = Get-ScheduledTask -TaskName 'AutomacaoWebStartup'
$taskSid = if ($task.Principal.UserId -match '^S-1-') {
    [Security.Principal.SecurityIdentifier]::new($task.Principal.UserId)
} else {
    [Security.Principal.NTAccount]::new($task.Principal.UserId).Translate([Security.Principal.SecurityIdentifier])
}
if ($taskSid.Value -ne $identity.User.Value -or (-not $Retomar -and -not $task.Settings.Enabled)) {
    throw 'Conta ou estado da tarefa web divergente.'
}
$root = 'C:\Automacao'
$backupRoot = 'E:\Sentinel\PostgreSQL\backups'
$python = Join-Path $root '.venv31410\Scripts\python.exe'
$helper = Join-Path $root 'scripts\database\cutover_regional_access.py'
$backupHelper = Join-Path $root 'scripts\database\postgresql_backup.py'
$ddl = Join-Path $root 'scripts\database\sql\053_regional_access_repository.sql'
$psql = 'C:\Program Files\PostgreSQL\18\bin\psql.exe'
$service = Join-Path $root 'servico_web.ps1'
$config = Join-Path $root 'instance\regional-access-storage.json'
$required = Join-Path $root 'instance\regional-access-sql-only.json'

function Assert-File {
    param([string]$Path)
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Arquivo ausente ou redirecionado.'
    }
}
function Invoke-Helper {
    param([string[]]$Arguments)
    $output = & $python -B -X utf8 $helper @Arguments
    $status = $LASTEXITCODE
    $output | Write-Host
    if ($status -ne 0) { throw 'Conferencia das permissoes nao confirmada.' }
    return (($output -join "`n") | ConvertFrom-Json)
}
function Assert-CutoverFolder {
    param([string]$Path)
    $item = Get-Item -LiteralPath $Path -Force
    if (-not [IO.Path]::IsPathRooted($Path) -or -not $item.PSIsContainer -or
        ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $item.Parent.FullName -ne $backupRoot -or
        $item.Name -cnotmatch '^regional-access-cutover-[0-9]{8}_[0-9]{6}_[0-9]{3}$') {
        throw 'Pasta de corte divergente.'
    }
    $acl = Get-Acl -LiteralPath $item.FullName
    if (-not $acl.AreAccessRulesProtected) { throw 'Pasta sem ACL restrita.' }
    $allowed = @($identity.User.Value, 'S-1-5-18', 'S-1-5-32-544')
    foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -eq 'Allow' -and $rule.IdentityReference.Value -notin $allowed) {
            throw 'Pasta permite outra identidade.'
        }
    }
    return $item.FullName
}
function Assert-Backup {
    param([string]$DumpName)
    if ($DumpName -cnotmatch '^sentinel-[0-9]{8}T[0-9]{12}Z.dump$') { throw 'Nome de backup divergente.' }
    $manifest = Join-Path (Join-Path $backupRoot 'automatico') ($DumpName -replace '\.dump$', '.json')
    $probe = @'
import json, sys
from pathlib import Path
from scripts.database.postgresql_backup import assert_backup_directory, load_manifest
try:
    assert_backup_directory()
    load_manifest(Path(sys.argv[1]))
    print(json.dumps({'backup_integridade_confirmada': True}))
except Exception:
    print(json.dumps({'backup_integridade_confirmada': False}))
    raise SystemExit(1)
'@
    $output = $probe | & $python -B -X utf8 - $manifest
    if ($LASTEXITCODE -ne 0) { throw 'Integridade do backup nao confirmada.' }
    $output | Write-Host
}
foreach ($file in @($python, $helper, $backupHelper, $ddl, $psql, $service)) { Assert-File $file }
foreach ($path in @($root, (Join-Path $root 'instance'), (Join-Path $root 'output'),
                    'E:\Sentinel', 'E:\Sentinel\PostgreSQL', $backupRoot)) {
    $item = Get-Item -LiteralPath $path -Force
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Diretorio ausente ou redirecionado.'
    }
}
if (-not $Retomar -and ((Test-Path -LiteralPath $config) -or (Test-Path -LiteralPath $required))) {
    throw 'Selecao existente. Nao repetir ativacao.'
}
Set-Location -LiteralPath $root
$stage = 'preflight'
$folder = $null
$taskDisabled = $false
$loadAttempted = [bool]$Retomar
try {
    if (-not $Retomar) {
        $review = Invoke-Helper @('--review', '--reviewed-source', $ReviewedSource, '--expected-digest', $ExpectedDigest)
        $destination = Invoke-Helper @('--check-database')
        if ($destination.schema_sql -ne 'ausente') { throw 'Schema ja existe. Nao repetir ativacao.' }
    } else {
        $folder = Assert-CutoverFolder $BackupDirectory
        Assert-File (Join-Path $folder 'backup-confirmado.json')
        $receipt = Get-Content -LiteralPath (Join-Path $folder 'backup-confirmado.json') -Raw | ConvertFrom-Json
        if (-not $receipt.backup_confirmado -or $receipt.arquivo -cnotmatch '^sentinel-[0-9]{8}T[0-9]+Z.dump$') {
            throw 'Recibo de backup divergente.'
        }
        Assert-File (Join-Path (Join-Path $backupRoot 'automatico') $receipt.arquivo)
        Assert-Backup $receipt.arquivo
    }
    $word = if ($Retomar) { 'RETOMAR SQL' } else { 'ATIVAR SQL' }
    if ((Read-Host ('Ensaio aprovado e outros escritores pausados? Digite ' + $word)) -cne $word) {
        throw 'Cancelado antes da parada da web.'
    }
    if (-not $Retomar) {
        $folder = Join-Path $backupRoot ('regional-access-cutover-' + (Get-Date -Format 'yyyyMMdd_HHmmss_fff'))
        New-Item -ItemType Directory -Path $folder -ErrorAction Stop | Out-Null
        $acl = Get-Acl -LiteralPath $folder
        $acl.SetAccessRuleProtection($true, $false)
        foreach ($sid in @($identity.User.Value, 'S-1-5-18', 'S-1-5-32-544') | Select-Object -Unique) {
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
                [Security.Principal.SecurityIdentifier]::new($sid), 'FullControl',
                'ContainerInherit,ObjectInherit', 'None', 'Allow'))
        }
        Set-Acl -LiteralPath $folder -AclObject $acl
        $stage = 'backup_atual'
        $output = & $python -B -X utf8 $backupHelper --backup
        if ($LASTEXITCODE -ne 0) { $output | Write-Host; throw 'Backup nao confirmado.' }
        $backup = ($output -join "`n") | ConvertFrom-Json
        if (-not $backup.backup_confirmado) { throw 'Backup nao confirmado.' }
        Assert-Backup $backup.arquivo
        $output | Write-Host
        $output | Set-Content -LiteralPath (Join-Path $folder 'backup-confirmado.json') -Encoding UTF8
    }
    $source = Join-Path $folder 'permissoes-regionais.json'
    $stage = 'parada_web'
    Disable-ScheduledTask -TaskName 'AutomacaoWebStartup' -ErrorAction Stop | Out-Null
    $taskDisabled = $true
    & $service -Action stop -ProjectDir $root -Port 5000
    if (-not $Retomar) {
        $stage = 'copia_congelada'
        $captured = Invoke-Helper @('--capture', '--source', $source, '--reviewed-source', $ReviewedSource,
            '--expected-digest', $ExpectedDigest, '--writers-stopped')
        if (-not $captured.conteudo_integral_confere_com_copia_revisada) { throw 'Copia divergente.' }
        $stage = 'schema_053'
        & $psql -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d sentinel -W -v ON_ERROR_STOP=1 -f $ddl
        if ($LASTEXITCODE -ne 0) { throw 'Schema nao confirmado.' }
        $stage = 'carga_sql'
        $loadAttempted = $true
        $loaded = Invoke-Helper @('--apply', '--source', $source, '--expected-digest', $ExpectedDigest, '--writers-stopped')
        if (-not $loaded.commit_executado) { throw 'Carga nao confirmada.' }
    }
    # Resume never calls --apply: first confirm the already committed authority.
    $stage = 'conferencia_integral_sql'
    $checked = Invoke-Helper @('--check-database', '--source', $source, '--expected-digest', $ExpectedDigest)
    if ($checked.revisao -ne 1 -or -not $checked.conteudo_integral_confere_com_origem) { throw 'SQL divergente.' }
    $stage = 'selecao_backend'
    $selected = Invoke-Helper @('--select', '--source', $source, '--expected-digest', $ExpectedDigest, '--writers-stopped')
    if ($selected.backend_permissoes_regionais -ne 'postgresql_exclusivo') { throw 'Selecao nao confirmada.' }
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
        Start-Sleep -Seconds 3
    }
    if (-not $healthy) { throw 'HTTP 200 nao confirmado. Preserve SQL e flags.' }
    $stage = 'conferencia_final'
    $final = Invoke-Helper @('--check-database', '--require-selected')
    if (-not $final.relatorio_sql_validado) { throw 'SQL final nao confirmado.' }
    Write-Output 'Permissoes regionais em PostgreSQL exclusivo; HTTP 200; AD nao alterado.'
    Write-Output ('Backup e copia restrita: ' + $folder)
    Write-Output 'Escopo e CRUD pelo navegador ainda precisam de conferencia. Nao repetir carga nem remover flags.'
} catch {
    Write-Output ('Ativacao interrompida na etapa: ' + $stage)
    if ($folder) { Write-Output ('Pasta para conferencia: ' + $folder) }
    if ($taskDisabled -and -not $loadAttempted -and
        -not (Test-Path -LiteralPath $required) -and -not (Test-Path -LiteralPath $config)) {
        try {
            Enable-ScheduledTask -TaskName 'AutomacaoWebStartup' -ErrorAction Stop | Out-Null
            & $service -Action start -ProjectDir $root -Port 5000
            Write-Output 'Carga nao tentada; reinicio do backend anterior solicitado.'
        } catch { Write-Output 'Reinicio anterior a carga nao confirmado.' }
    }
    throw 'Preserve backup e selecao; envie etapa e retorno sanitizado. Nao repetir automaticamente.'
}
