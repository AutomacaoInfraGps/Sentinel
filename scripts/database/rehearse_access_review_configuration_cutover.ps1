[CmdletBinding()]
param([switch]$SomentePlano)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
if ($SomentePlano) {
    Write-Output 'Congela configuracao atual e marcadores historicos; backup atual de sentinel e nova restauracao isolada.'
    Write-Output 'Aplica 054-057 somente no novo isolado e confere carga atomica, selecao temporaria e edicao CAS.'
    Write-Output 'Nao pausa/reinicia web ou PAD. Nao executa jobs. Preserva fontes, copia e isolados anteriores.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL' -or
    ($env:SENTINEL_RUNTIME_MODE -and $env:SENTINEL_RUNTIME_MODE -ne 'production')) {
    throw 'Execute somente no Rigel de producao.'
}
$root='C:\Automacao'
$bin='C:\Program Files\PostgreSQL\18\bin'
$backupRoot='E:\Sentinel\PostgreSQL\backups'
$python=Join-Path $root '.venv31410\Scripts\python.exe'
$test=Join-Path $root 'scripts\database\rehearse_access_review_configuration_cutover.py'
$psql=Join-Path $bin 'psql.exe'
$ddls=@('054_access_review_configuration_repository.sql','055_access_review_execution_configuration.sql',
        '056_access_review_configuration_provenance.sql','057_access_review_configuration_retention.sql') |
    ForEach-Object { Join-Path $root ('scripts\database\sql\'+$_) }
foreach ($path in @($python,$test)+@($ddls)+@('psql.exe','pg_dump.exe','pg_restore.exe','createdb.exe' |
    ForEach-Object { Join-Path $bin $_ })) {
    $item=Get-Item -LiteralPath $path -Force
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Dependencia ausente ou redirecionada.' }
}
foreach ($path in @('E:\Sentinel','E:\Sentinel\PostgreSQL',$backupRoot)) {
    $item=Get-Item -LiteralPath $path -Force
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Pasta ausente ou redirecionada.' }
}
$identity=[Security.Principal.WindowsIdentity]::GetCurrent()
$taskUser=(Get-ScheduledTask -TaskName 'AutomacaoWebStartup').Principal.UserId
if ($taskUser -match '^S-1-') {
    $taskSid=[Security.Principal.SecurityIdentifier]::new($taskUser)
} else {
    $taskSid=[Security.Principal.NTAccount]::new($taskUser).Translate([Security.Principal.SecurityIdentifier])
}
if ($identity.User.Value -ne $taskSid.Value) { throw 'Execute na mesma conta Windows da tarefa web.' }
$stage='copia_restrita'
$database=$null
$folder=$null
try {
    $stamp=Get-Date -Format 'yyyyMMdd_HHmmss_fff'
    $database='sentinel_access_review_config_rehearsal_'+$stamp
    if ($database -cnotmatch '^sentinel_access_review_config_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$') { throw 'Destino isolado invalido.' }
    $folder=Join-Path $backupRoot ('access-review-config-final-rehearsal-'+$stamp)
    New-Item -ItemType Directory -Path $folder -ErrorAction Stop | Out-Null
    $acl=Get-Acl -LiteralPath $folder
    $acl.SetAccessRuleProtection($true,$false)
    foreach ($sid in @($identity.User.Value,'S-1-5-18','S-1-5-32-544') | Select-Object -Unique) {
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
            [Security.Principal.SecurityIdentifier]::new($sid),'FullControl',
            'ContainerInherit,ObjectInherit','None','Allow'))
    }
    Set-Acl -LiteralPath $folder -AclObject $acl
    $source=Join-Path $folder 'configuracoes-corte.json'
    & $python -B -X utf8 $test --capture $source
    if ($LASTEXITCODE -ne 0) { throw 'Origem nao confirmada.' }
    if ((Read-Host 'Confira as contagens. Sem iniciar revisoes durante o ensaio, digite ENSAIAR') -cne 'ENSAIAR') {
        throw 'Ensaio nao confirmado.'
    }
    $stage='backup_atual'
    $dump=Join-Path $folder 'sentinel.dump'
    & (Join-Path $bin 'pg_dump.exe') -h 127.0.0.1 -p 5433 -U sentinel_admin -W -Fc --file $dump sentinel
    if ($LASTEXITCODE -ne 0) { throw 'Backup nao confirmado.' }
    & (Join-Path $bin 'pg_restore.exe') --list $dump | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Catalogo do backup nao confirmado.' }
    $stage='novo_banco_isolado'
    & (Join-Path $bin 'createdb.exe') -h 127.0.0.1 -p 5433 -U sentinel_admin -W --owner=sentinel_admin --template=template0 $database
    if ($LASTEXITCODE -ne 0) { throw 'Criacao nao confirmada.' }
    $restrict=@"
REVOKE ALL ON DATABASE "$database" FROM PUBLIC;
GRANT CONNECT ON DATABASE "$database" TO sentinel_collector;
"@
    $restrict | & $psql -X -q -h 127.0.0.1 -p 5433 -U sentinel_admin -d $database -W -v ON_ERROR_STOP=1 -f -
    if ($LASTEXITCODE -ne 0) { throw 'ACL do isolado nao confirmada.' }
    $stage='restauracao_isolada'
    & (Join-Path $bin 'pg_restore.exe') -h 127.0.0.1 -p 5433 -U sentinel_admin -W --dbname $database --exit-on-error --single-transaction $dump
    if ($LASTEXITCODE -ne 0) { throw 'Restauracao nao confirmada.' }
    $stage='schemas_054_057_somente_isolado'
    $pgArguments=@('-X','-q','-h','127.0.0.1','-p','5433','-U','sentinel_admin','-d',$database,'-W','-v','ON_ERROR_STOP=1')
    foreach ($ddl in $ddls) { $pgArguments+=@('-f',$ddl) }
    & $psql @pgArguments
    if ($LASTEXITCODE -ne 0) { throw 'Schemas isolados nao confirmados.' }
    $stage='corte_completo_isolado'
    & $python -B -X utf8 $test --database $database --source $source
    if ($LASTEXITCODE -ne 0) { throw 'Ensaio nao confirmado.' }
    Write-Output 'Corte ensaiado somente no novo isolado; fontes e isolados anteriores preservados. Producao nao ativada.'
    Write-Output ('Copia restrita e backup: '+$folder)
} catch {
    Write-Output ('Ensaio interrompido na etapa: '+$stage)
    if ($database) { Write-Output ('Banco isolado reservado/preservado: '+$database) }
    if ($folder) { Write-Output ('Copia restrita preservada: '+$folder) }
    throw 'Preserve os arquivos e envie retorno sanitizado. Nao repetir automaticamente.'
}
