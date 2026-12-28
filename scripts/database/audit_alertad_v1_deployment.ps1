[CmdletBinding()]
param([switch]$SomentePlano)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
if ($SomentePlano) {
    'Ler tarefas V1 e linhas de comando de processos Python; nao executar seus comandos.'
    'Comparar seis modulos e arquivos declarados, exportando somente indicadores.'
    'Conferir dependencias do Python alvo e identidade SQL somente por leitura.'
    return
}
if ($env:COMPUTERNAME -ne 'RIGEL') {throw 'Execute no Rigel.'}
Set-Location -LiteralPath 'C:\Automacao'
function Resolve-Sid([string]$Account) {
    if ($Account -match '^S-1-') {return $Account}
    return ([Security.Principal.NTAccount]::new($Account).Translate([Security.Principal.SecurityIdentifier])).Value
}
$consoleSid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$webSid=Resolve-Sid ([string](Get-ScheduledTask -TaskName 'AutomacaoWebStartup').Principal.UserId)
if ($consoleSid -ne $webSid) {throw 'Execute na mesma conta Windows da web.'}
$tasks=@()
foreach ($task in @(Get-ScheduledTask -ErrorAction Stop)) {
    $actions=@($task.Actions | Where-Object {$_.PSObject.Properties['Execute']})
    $text=$task.TaskName+' '+(($actions | ForEach-Object {$_.Execute+' '+$_.Arguments}) -join ' ')
    if ($text -notmatch '(?i)alertad' -or $text -match '(?i)alertad[_-]v2|alertad-test[\\/]v2') {continue}
    $same=$false
    try {$same=(Resolve-Sid ([string]$task.Principal.UserId)) -eq $consoleSid} catch {}
    $commands=@($actions | ForEach-Object {'"'+$_.Execute+'" '+$_.Arguments})
    $tasks += [ordered]@{enabled=[bool]$task.Settings.Enabled;running=($task.State -eq 'Running');
        account_matches_console=$same;actions=@($commands)}
}
$processes=@()
$processQuery=$false
try {
    # Query only Python executables; no AD or remote host access.
    $rows=@(Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" -ErrorAction Stop)
    $processes=@($rows | Where-Object {
        $_.CommandLine -match '(?i)alertad' -and
        $_.CommandLine -notmatch '(?i)alertad[_-]v2|alertad-test[\\/]v2|audit_alertad|rehearse_alertad'
    } | ForEach-Object {[string]$_.CommandLine})
    $processQuery=$true
} catch {}
# Raw inventory stays in memory/stdin. Do not print it, save it, or execute it.
$inventory=[ordered]@{tasks=@($tasks);processes=@($processes);process_query_ok=$processQuery}
$OutputEncoding=[Text.UTF8Encoding]::new($false)
$inventory | ConvertTo-Json -Depth 6 -Compress |
    & '.\.venv31410\Scripts\python.exe' -B -X utf8 '.\scripts\database\audit_alertad_v1_deployment.py'
if ($LASTEXITCODE -ne 0) {throw 'Conferencia nao confirmada; envie somente o retorno sanitizado.'}
