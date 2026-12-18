[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
$root = 'C:\Automacao'
$python = Join-Path $root '.venv31410\Scripts\python.exe'
$migration = Join-Path $root 'scripts\database\migrate_access_review_history.py'

function Resolve-Sid {
    param([string]$Account)
    if ($Account -match '^S-1-') { return $Account }
    return ([Security.Principal.NTAccount]::new($Account).Translate([Security.Principal.SecurityIdentifier])).Value
}

try {
    $current = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $web = Get-ScheduledTask -TaskName 'AutomacaoWebStartup' -ErrorAction Stop
    $webSid = Resolve-Sid ([string]$web.Principal.UserId)
    $pattern = 'services[.\\/]access_review_v1[.\\/](run_automate|run_monthly|watchdog|front_test|integrated_test)'
    $tasks = @()
    foreach ($task in @(Get-ScheduledTask -ErrorAction Stop)) {
        if (@($task.Actions | Where-Object {
            $_.PSObject.Properties['Execute'] -and ($_.Execute+' '+$_.Arguments) -match $pattern
        }).Count) {
            $same = $null
            try { $same = (Resolve-Sid ([string]$task.Principal.UserId)) -eq $webSid } catch {}
            $tasks += [ordered]@{
                habilitada = [bool]$task.Settings.Enabled
                executando = ($task.State -eq 'Running')
                conta_confere_com_web = $same
            }
        }
    }
    $processes = @(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
        $_.CommandLine -and $_.CommandLine -match $pattern
    })
    $executor = [Environment]::GetEnvironmentVariable('SENTINEL_AD_EXECUTOR', 'Process')
    $account = [Environment]::GetEnvironmentVariable('SENTINEL_AUTOMATE_WINDOWS_ACCOUNT', 'Process')
    $sameAccount = $null
    if ($account) {
        try { $sameAccount = (Resolve-Sid $account) -eq $webSid } catch {}
    }
    $interpreters = @()
    $probe = @'
import importlib.util, json, sys
print(json.dumps({'python': '.'.join(map(str, sys.version_info[:3])), 'psycopg_disponivel': importlib.util.find_spec('psycopg') is not None}))
'@
    foreach ($name in @('.venv31410', '.venv')) {
        $executable = Join-Path $root ($name+'\Scripts\python.exe')
        if (-not (Test-Path -LiteralPath $executable -PathType Leaf)) {
            $interpreters += [ordered]@{ambiente=$name; presente=$false}
            continue
        }
        $raw = @($probe | & $executable -B -X utf8 - 2>$null)
        if ($LASTEXITCODE -ne 0) { throw 'Sondagem Python nao confirmada.' }
        $checked = ($raw -join "`n") | ConvertFrom-Json
        $interpreters += [ordered]@{ambiente=$name; presente=$true; python=$checked.python; psycopg_disponivel=[bool]$checked.psycopg_disponivel}
    }
    $report = [ordered]@{
        modo = 'preflight_revisao_acessos_somente_leitura'
        conta_atual_confere_com_web = ($current -eq $webSid)
        tarefas_locais_identificadas = $tasks
        processos_locais_identificados = $processes.Count
        consulta_processos_nao_comprova_ausencia_de_executor_oculto = $true
        executor_declarado_no_console = $(if ($executor -eq 'power_automate') {'power_automate'} elseif (-not $executor -or $executor -eq 'local') {'local_ou_pad_direto'} else {'outro'})
        conta_automate_declarada_no_console = [bool]$account
        conta_automate_confere_com_web = $sameAccount
        ambiente_efetivo_web_e_pad_nao_comprovado = $true
        fluxo_cloud_e_acao_pad_nao_inspecionados = $true
        interpretes = $interpreters
        tarefas_alteradas = $false
        processos_encerrados = $false
        credenciais_tecnicas_acessadas = $false
        nomes_contas_comandos_e_segredos_exportados = $false
    }
    $report | ConvertTo-Json -Depth 6
    & $python -B -X utf8 $migration --check-database
    if ($LASTEXITCODE -ne 0) { throw 'Conferencia SQL nao confirmada. Envie o retorno.' }
} catch {
    throw 'Preflight nao confirmado. Envie somente o retorno sanitizado; nenhuma tarefa foi alterada.'
}
