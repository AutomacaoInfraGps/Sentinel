# AlertAD — atualização controlada de HML

Entrega: 19/11/2026. Validação visual confirmada pelo responsável nesta data.
Pacote: `AlertAD-atualizacao-20261119.zip` e arquivo `.zip.sha256` correspondente.

## Estado e referência vigente

Este é o último guia dos pacotes de HML, mantido como documentação da atualização
já concluída pelo responsável em 19/11/2026. Não representa uma nova pendência
nem uma instrução para repetir a instalação. Pacote preservado no workspace:
`output/infra-alertad/AlertAD-atualizacao-20261119.zip`, com SHA-256
`124c61c4118be3becb15b65827165366c2a692f9ed1ab15e7961c1afb74ef70e`.

Produção segue o fluxo PR → revisão → merge → git pull pelo dono do Sentinel,
documentado em [ALERTAD-INSTALACAO-PRODUCAO.md](ALERTAD-INSTALACAO-PRODUCAO.md).
Não copiar arquivos do pacote para publicar produção. Conteúdo de interface e
referências dentro do ZIP representam a versão histórica dessa entrega HML.
Os ajustes posteriores de interface seguem pelo PR, não pela reexecução da HML.

## Escopo da atualização de HML

Atualizar somente o worker de HML em `C:\AlertAD-Test\app`, preservando o banco
`C:\AlertAD-Test\data\coleta-smoke.db`, configurações, inventário, venv e logs.
O banco já foi confirmado no esquema 7; esta entrega mantém esse esquema.

O responsável confirmou que existe somente o site de produção no Rigel.
Portanto, **não copiar `sentinel/` ou `review/` para `C:\Automacao` nesta etapa**.
A interface validada localmente está reservada para atualização posterior.
Não alterar `AlertAD-Production`, sua identidade ou o sincronizador.
Graph real está fora da homologação; os envios ficam com o outro administrador.
Os comandos abaixo são para o responsável executar no Rigel, não foram executados
pelo agente. Não provocar falhas de senha ou bloqueios de contas reais para testar.

## Conteúdo do pacote

- `worker/`: código completo do worker, scripts, exemplos e documentação.
- `sentinel/`: módulos do AlertAD e arquivos da interface compatíveis entre si;
  reservados para a futura atualização do Sentinel.
- `review/web_config.py` e `review/web_config.patch`: referência para revisão da
  aplicação compartilhada. Não substituir esse arquivo em produção sem comparar
  as alterações existentes no servidor e obter autorização para essa etapa.
- `HOMOLOGACAO-LOCAL.md`: resultados e escopo dos testes.
- `SHA256SUMS.json`: hashes dos arquivos; `RELEASE.json`: identificação da entrega.

Nenhum banco, configuração preenchida, credencial, inventário, cache, log ou
ambiente virtual foi incluído. Mantido somente o pacote HML desta entrega;
pacotes anteriores e relatórios intermediários foram removidos na limpeza.

## 1. Copiar, conferir e extrair

Copiar ZIP e `.sha256` para `C:\AlertAD-Test\pacotes`. No PowerShell elevado:

```powershell
$ErrorActionPreference = 'Stop'
$zip = 'C:\AlertAD-Test\pacotes\AlertAD-atualizacao-20261119.zip'
$expected = ((Get-Content -LiteralPath ($zip + '.sha256') -Raw).Trim() -split '\s+')[0]
if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ine $expected) {
    throw 'Hash do ZIP divergente. Não atualizar.'
}
$stage = Join-Path 'C:\AlertAD-Test\staging' ('20261119-' + [guid]::NewGuid().ToString('N'))
Expand-Archive -LiteralPath $zip -DestinationPath $stage
$manifest = Get-Content -LiteralPath (Join-Path $stage 'SHA256SUMS.json') -Raw | ConvertFrom-Json
$stageRoot = [IO.Path]::GetFullPath($stage) + '\'
foreach ($item in $manifest.PSObject.Properties) {
    $file = [IO.Path]::GetFullPath((Join-Path $stage $item.Name))
    if (-not $file.StartsWith($stageRoot, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Caminho fora da pasta de preparação.'
    }
    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ine $item.Value) {
        throw 'Arquivo divergente do manifesto. Não atualizar.'
    }
}
Write-Host 'Pacote conferido. Nenhuma instalação alterada.'
```

Usar a mesma janela para os próximos blocos, preservando `$stage`. Se houver
erro em qualquer etapa, interromper e preservar os arquivos e o banco.

## 2. Parar somente HML e fazer novo backup

```powershell
$db = 'C:\AlertAD-Test\data\coleta-smoke.db'
$app = 'C:\AlertAD-Test\app'
$python = Join-Path $app '.venv\Scripts\python.exe'
foreach ($file in @($db, $python, 'C:\AlertAD-Test\config\settings.hml.json',
                     'C:\AlertAD-Test\contas-escopo\contas-escopo.json')) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) {
        throw 'Arquivo obrigatório da instalação HML não encontrado.'
    }
}
foreach ($name in @('AlertAD-HML-Continuous', 'AlertAD-HML-Smoke')) {
    $task = Get-ScheduledTask -TaskName $name
    Disable-ScheduledTask -TaskName $name | Out-Null
    if ($task.State -eq 'Running') { Stop-ScheduledTask -TaskName $name }
}
$running = Get-CimInstance Win32_Process | Where-Object {
    $_.Name -match '^python(w)?\.exe$' -and $_.CommandLine -like ('*' + $db + '*')
}
if ($running) { throw 'Há processo usando o banco HML. Não copiar o código.' }
$backup = Join-Path 'C:\AlertAD-Test\backups' ('pre-20261119-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $backup | Out-Null
Copy-Item -LiteralPath $app -Destination (Join-Path $backup 'app') -Recurse
Copy-Item -LiteralPath 'C:\AlertAD-Test\config' -Destination (Join-Path $backup 'config') -Recurse
& $python -c "import sqlite3,sys; from pathlib import Path; s=sqlite3.connect(Path(sys.argv[1]).resolve().as_uri()+'?mode=ro',uri=True); t=sqlite3.connect(sys.argv[2]); s.backup(t); t.close(); s.close()" $db (Join-Path $backup 'coleta-smoke.db')
if ($LASTEXITCODE -ne 0) { throw 'Backup SQLite falhou. Não atualizar.' }
Write-Host "Backup de HML concluído: $backup"
```

Se o processo HML não encerrar imediatamente, aguardar e repetir somente a
conferência antes de prosseguir. Não encerrar processos ou tarefas de produção.
O backup pode conter segredos locais: protegê-lo e não enviar seu conteúdo ao chat.

## 3. Copiar o worker e executar Smoke

```powershell
Get-ChildItem -LiteralPath (Join-Path $stage 'worker') -Force |
    Copy-Item -Destination $app -Recurse -Force
$env:PYTHONPATH = 'C:\Automacao;' + $env:PYTHONPATH
Set-Location $app
& '.\scripts\run_worker.ps1' `
    -Database $db `
    -Settings 'C:\AlertAD-Test\config\settings.hml.json' `
    -LogFile 'C:\AlertAD-Test\logs\conta-servico-smoke.jsonl' `
    -AccountScope 'C:\AlertAD-Test\contas-escopo\contas-escopo.json' `
    -DryRun -Once
if ($LASTEXITCODE -ne 0) { throw 'Smoke falhou. Manter HML parada e preservar o backup.' }
& $python '.\alertad.py' status $db --dry-run
if ($LASTEXITCODE -ne 0) { throw 'Status falhou. Não reiniciar HML.' }
```

Esperado: retorno zero, esquema 7 e `dry_run`, histórico preservado, sem ocorrências
novas inesperadas. **Não usar `InitializeAtEnd`**: o cursor existente deve continuar.
O Smoke usa fontes e consultas já configuradas; não envia Graph. Ele não substitui
a conferência das saídas. Não alterar settings ou reconfigurar o AD nesta etapa.

## 4. Retomar a tarefa contínua

Depois de conferir o Smoke, manter `AlertAD-HML-Smoke` desabilitada. Confirmar na
ação de `AlertAD-HML-Continuous` o banco de HML, `DryRun`, `AccountScope` e ausência
de `Once`/`InitializeAtEnd`, preservando os argumentos anteriores aprovados.

```powershell
Enable-ScheduledTask -TaskName 'AlertAD-HML-Continuous' | Out-Null
Start-ScheduledTask -TaskName 'AlertAD-HML-Continuous'
Get-ScheduledTask -TaskName 'AlertAD-HML-Continuous' | Select-Object TaskName, State
```

Conferir `Running` e ciclos novos no log após essa execução. A observação real dos
65 minutos não é condição de aceite, por decisão do responsável; as duas consultas
extras foram cobertas nos testes locais. Não concluir a atualização somente por
uma linha antiga de log ou pela existência do pacote.

## Recuperação e próxima etapa

Em caso de falha, manter somente HML parada, preservar evidências e restaurar
conjuntamente código e banco do mesmo backup após conferir os destinos.
Não apagar banco, recomeçar checkpoint ou improvisar mudanças em produção.

A publicação de produção será uma etapa separada, via PR e Git conforme o
roteiro de produção vinculado no início. Não copiar o conteúdo de sentinel/
ou review/ deste pacote histórico para instalar produção.

## Consolidação da validação

- HML: responsável confirmou execução integral do guia, incluindo backup,
  atualização, Smoke e retomada da coleta contínua; não repetida pelo agente.
- Núcleo AlertAD: 237 testes aprovados na última execução.
- Sentinel: 45/45 testes aprovados após atualizar a regressão de filtros.
- JavaScript real com DOM sintético e API/worker/SQLite locais: 46 requisições,
  filtros independentes, notificações, paginação sem repetir cabeçalhos e retorno
  à aba Fortinet sem atualização automática aprovados.
- Aceite visual geral confirmado pelo responsável em 19/11/2026.
- Graph real permanece com o outro administrador; observação real de 65 minutos
  dispensada. Nenhuma publicação em produção foi executada pelo agente.

Detalhes técnicos atuais e regras em services/alertad_v1/MONITORAMENTO_CONTAS.md.
Relatórios intermediários foram consolidados neste registro; testes e simulação
local permanecem disponíveis no repositório para repetição futura.
