[CmdletBinding()]
param([switch]$Leve)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
$root = 'C:\Automacao'
$python = Join-Path $root '.venv31410\Scripts\python.exe'

# Do not export commands, task names, identities, environment or paths.
try {
    $tasks = @()
    foreach ($task in @(Get-ScheduledTask -ErrorAction Stop)) {
        $actions = @($task.Actions | Where-Object { $_.PSObject.Properties['Execute'] })
        $text = $task.TaskName + ' ' + (($actions | ForEach-Object { $_.Execute + ' ' + $_.Arguments }) -join ' ')
        if ($text -notmatch '(?i)alertad') { continue }
        $version = 'nao_identificada'
        if ($text -match '(?i)alertad[_-]v2|alertad-test[\\/]v2') { $version = 'v2' }
        elseif ($text -match '(?i)alertad[_-]v1|alertad-production') { $version = 'v1' }
        $tasks += [ordered]@{
            versao_indicada_no_comando = $version
            habilitada = [bool]$task.Settings.Enabled
            executando = ($task.State -eq 'Running')
        }
    }
    [ordered]@{
        modo = 'levantamento_tarefas_alertad_somente_leitura'
        consulta_confirmada = $true
        tarefas_candidatas = @($tasks)
        argumentos_arquivos_de_wrapper_e_ambiente_efetivo_nao_inspecionados = $true
        tarefa_executando_nao_comprova_saude = $true
        tarefas_alteradas = $false
        nomes_contas_comandos_e_segredos_exportados = $false
    } | ConvertTo-Json -Depth 5
} catch {
    [ordered]@{ modo = 'levantamento_tarefas_alertad_somente_leitura'; consulta_confirmada = $false; tarefas_alteradas = $false } | ConvertTo-Json
}
$arguments = @('-B', '-X', 'utf8', (Join-Path $root 'scripts\database\audit_alertad_source.py'))
if ($Leve) { $arguments += '--light' }
& $python @arguments
if ($LASTEXITCODE -ne 0) { throw 'Leitura nao confirmada; envie somente os retornos sanitizados acima.' }
