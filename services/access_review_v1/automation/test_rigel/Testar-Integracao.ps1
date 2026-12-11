[CmdletBinding()]
param(
    [ValidateSet('Iniciar', 'Concorrencia', 'ExecutarPAD', 'SessoesEtapa2', 'Sessoes', 'Seguranca', 'Painel')]
    [string]$Acao = 'Iniciar',
    [string]$Conta = 'GALAXIA\validacao.regional',
    [string]$ExecutionId,
    [ValidateSet('Manual','Mensal')]
    [string]$Origem = 'Manual',
    [string[]]$Participantes,
    [string]$Desconectar,
    [string]$Python = 'C:\Automacao\.venv\Scripts\python.exe'
)
$ErrorActionPreference = 'Stop'
if ([IO.Path]::GetFullPath($PSScriptRoot).TrimEnd('\') -ine 'C:\testes') {
    throw 'O roteiro deve ser extraido em C:\testes; nenhuma instalacao de producao sera utilizada.'
}
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw 'Python informado nao foi encontrado.' }
Push-Location -LiteralPath $PSScriptRoot
try {
    & $Python -B -c 'from pathlib import Path; from services.access_review_v1.rigel_test import verify_package; verify_package(Path.cwd())'
    if ($LASTEXITCODE -ne 0) { throw 'Pacote nao passou pela verificacao de integridade.' }
    switch ($Acao) {
        'Painel' {
            $env:SENTINEL_AUTOMATE_WINDOWS_ACCOUNT = $Conta
            & $Python -B -m services.access_review_v1.front_test
        }
        'Seguranca' {
            if ($Participantes.Count) {
                if ($Participantes.Count -ne 2 -or -not $Desconectar) { throw 'Informe dois participantes e o alvo do teste de cancelamento.' }
                & $Python -B -m services.access_review_v1.security_test --participants $Participantes --disconnect-account $Desconectar --account $Conta
            } else {
                & $Python -B -m services.access_review_v1.security_test
            }
        }
        'Sessoes' {
            if ($Participantes.Count -ne 2) { throw 'Informe duas contas em -Participantes, no formato DOMINIO\conta, excluindo a ContaServico.' }
            if (-not $Desconectar) { throw 'Informe em -Desconectar a unica conta cuja conexao pode ser desconectada.' }
            & $Python -B -m services.access_review_v1.session_test --participants $Participantes --account $Conta --disconnect-account $Desconectar
        }
        'SessoesEtapa2' {
            if ($Participantes.Count -ne 2 -or -not $Desconectar) { throw 'Informe dois participantes e a unica conta alvo em -Desconectar.' }
            & $Python -B -m services.access_review_v1.session_test --participants $Participantes --account $Conta --disconnect-account $Desconectar --phase consent
        }
        'Iniciar' { & $Python -B -m services.access_review_v1.integrated_test run --account $Conta }
        'Concorrencia' { & $Python -B -m services.access_review_v1.integrated_test busy }
        'ExecutarPAD' {
            if ($Origem -eq 'Mensal') {
                # Origem é constante do fluxo de recorrência; não vem do JSON HTTP manual.
                $idMensal = if ($ExecutionId) { ([guid]$ExecutionId).ToString() } else { [guid]::NewGuid().ToString() }
                & $Python -B -m services.access_review_v1.run_monthly --inside-pad --execution-id $idMensal
                break
            }
            if (-not $ExecutionId) { throw 'ID de execucao nao recebido do fluxo de nuvem.' }
            $idValidado = ([guid]$ExecutionId).ToString()
            & $Python -B -m services.access_review_v1.run_automate --execution-id $idValidado
        }
    }
    $codigoSaida = $LASTEXITCODE
} finally { Pop-Location }
exit $codigoSaida
