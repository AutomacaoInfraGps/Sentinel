# AlertAD V2 — HML funcional de cinco minutos

> Histórico dos pilotos iniciais. Para continuidade, usar o roteiro consolidado em [Revisão integrada](ALERTAD-V2-REVISAO-INTEGRADA.md); não repetir a sequência de microtestes abaixo a cada ajuste.

## Execução confirmada pelo usuário em 03/12/2026

O usuário retornou `status=stopped`, 290 rodadas, 1.131 entradas capturadas e
1.131 consumidas, filas recente/histórica zeradas, zero retentativas de banco
ocupado, zero duplicações de captura e zero envios externos. A última leitura
recente foi confirmada às 08:31:56 de Brasília; o heartbeat final correspondeu
a 11:31:56 UTC. O histórico ficou pausado, com um recorte a recuperar e nenhuma
lacuna registrada. Esses resultados comprovam o percurso funcional curto, não
carga sustentada ou completude histórica. Consumo inclui aplicação, filtragem e
quarentena. O resumo posterior confirmou 1.131 entradas aplicadas, zero filtradas
e zero em quarentena, em 13 contas. Foi registrado um alerta crítico e uma
intenção interna pendente, sem mensagens enviadas nem alteração de banco pelo
resumo. Não foram observados bloqueios no estado de referência. Esse cenário
não comprova, por si só, as regras de bloqueio ou validade nos dados reais.

## Finalidade

Validar a ligação do leitor Windows ao journal, à detecção e ao estado de saúde
da V2. O diagnóstico sem banco já foi confirmado pelo usuário no Rigel; o runner
abaixo foi testado localmente com fonte simulada, mas ainda precisa dessa HML.

O worker manual da V1 iniciado por `apply_and_start_origin_hml.ps1` pode continuar
como está. Não executar esse script novamente. A V2 usa exclusivamente
`C:\AlertAD-Test\v2-state\capture.db` e `effects.db`, com identidades e esquemas
próprios. Não abre `coleta-smoke.db` nem bancos produtivos e não altera tarefas.

Sem a opção explícita de piloto AD, este procedimento não consulta o diretório.
O runner não possui cliente de envio Graph, Teams ou e-mail. A outbox contém apenas
intenções internas sem consumidor de envio. A exceção Fortinet é configurada
somente para falhas de acesso; suas contagens e bloqueios são preservados.

## Preparação

Copiar novamente a versão atualizada de `services/alertad_v2` para
`C:\AlertAD-Test\v2`, incluindo `scripts`, `src` e `tests`. O novo comando é
`scripts\run_hml.py`; `probe_windows.py` continua disponível como diagnóstico
somente leitura. Esta cópia não substitui `C:\AlertAD-Test\app`.

## Executar no Rigel

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $pythonV2 = 'C:\AlertAD-Test\app\.venv\Scripts\python.exe'
    $runnerV2 = 'C:\AlertAD-Test\v2\scripts\run_hml.py'
    $escopoV2 = 'C:\AlertAD-Test\contas-escopo\contas-escopo.json'

    foreach ($arquivoV2 in @($pythonV2, $runnerV2, $escopoV2)) {
        if (-not (Test-Path -LiteralPath $arquivoV2 -PathType Leaf)) {
            throw "Arquivo necessario nao encontrado: $arquivoV2"
        }
    }

    & $pythonV2 -B $runnerV2 --duration 300 --scope $escopoV2
    if ($LASTEXITCODE -ne 0) {
        throw 'HML V2 encerrou com falha. Traga o JSON exibido; nao altere o banco ou a tarefa da V1.'
    }
}
```

Deixar a janela aberta. A execução termina após cinco minutos, ao concluir sua
rodada limitada e encerrar o subprocesso. Ela imprime métricas sanitizadas a cada
dez segundos e mantém `v2-state\health.json` atualizado. Não iniciar uma segunda
instância da V2: o lock do sistema operacional protege seu diretório de estado.

Não usar `--recover-history` neste teste enquanto a V1 estiver recuperando dados.
Por padrão, o marco histórico é preservado no plano, mas sua leitura fica pausada.
Por isso, `context_complete=false`, `recovery_enabled=false` e situação
`recovering` podem persistir durante toda a execução. Não significam travamento.
Esta coexistência não serve para medir capacidade de cada motor no hardware.

O escopo é carregado uma vez, com contas `Enabled=true`, SID e domínio do arquivo
existente; não consulta nem modifica o AD. A V2 ainda não é substituta funcional
da V1: validade, agenda de desbloqueio e interface permanecem fora deste teste.

## Conferir ao terminar ou durante a execução

Em outra janela do Rigel:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $pythonV2 = 'C:\AlertAD-Test\app\.venv\Scripts\python.exe'
    $runnerV2 = 'C:\AlertAD-Test\v2\scripts\run_hml.py'

    foreach ($arquivoV2 in @($pythonV2, $runnerV2)) {
        if (-not (Test-Path -LiteralPath $arquivoV2 -PathType Leaf)) {
            throw "Arquivo necessario nao encontrado: $arquivoV2"
        }
    }

    & $pythonV2 -B $runnerV2 --health
    if ($LASTEXITCODE -ne 0) {
        throw 'Nao foi possivel ler a saude da V2. Traga o JSON exibido.'
    }
}
```

Esse comando lê somente o JSON; não inicia worker nem abre banco.

Trazer a última saída da execução e o resultado de `--health`. Campos principais:

- `captured_entries`: novas evidências persistidas nesta execução.
- `duplicate_entries`: posições repetidas reconhecidas na captura.
- `processed_entries`: entradas com efeito/filtragem/quarentena e consumo confirmados,
  não quantidade de logins únicos.
- `pending`: fila por via, sem inventário de contas.
- `last_recent_read_utc`: última leitura recente bem-sucedida; pode haver leitura
  válida sem novas entradas.
- `database_busy_retries`: contenções transitórias; não oculta outros erros SQLite.
- `reader`: subprocesso vivo, estado e último erro sanitizado.
- `status=stopped`: conclusão esperada. `heartbeat_expired` indica que uma execução
  não concluída deixou de atualizar a saúde por mais de 90 segundos.
- `storage_pressure`: captura pausada por reserva de disco; não apagar histórico.
  `queue_pressure`: novas leituras pausadas enquanto a fila confirmada é drenada.
- `external_messages`: deve permanecer zero.

Os bancos contêm dados operacionais locais. Não copiá-los para o Git nem anexá-los
à conversa para esta conferência; trazer somente os JSONs sanitizados.

## Conferir os efeitos sem iniciar outro worker

Atualizar estes dois arquivos da cópia de HML com as versões do workspace:

- `services/alertad_v2/scripts/run_hml.py` → `C:\AlertAD-Test\v2\scripts\run_hml.py`
- `services/alertad_v2/src/alertad_v2/summary.py` → `C:\AlertAD-Test\v2\src\alertad_v2\summary.py`

Com a V2 concluída (`stopped`), executar:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $pythonV2 = 'C:\AlertAD-Test\app\.venv\Scripts\python.exe'
    $runnerV2 = 'C:\AlertAD-Test\v2\scripts\run_hml.py'
    $summaryV2 = 'C:\AlertAD-Test\v2\src\alertad_v2\summary.py'

    foreach ($arquivoV2 in @($pythonV2, $runnerV2, $summaryV2)) {
        if (-not (Test-Path -LiteralPath $arquivoV2 -PathType Leaf)) {
            throw "Arquivo necessario nao encontrado: $arquivoV2"
        }
    }

    & $pythonV2 -B $runnerV2 --summary
    if ($LASTEXITCODE -ne 0) {
        throw 'Resumo V2 falhou. Traga o JSON exibido; nao reinicie nenhum worker.'
    }
}
```

O comando verifica o estado concluído, obtém o lock da V2 e abre somente seu banco
de efeitos em modo somente leitura. Não cria/migra banco nem inicia leitor,
worker ou integração. As consultas têm prazo de dois segundos e contam os dados
retidos em todas as execuções da V2, não apenas a última sessão. `applied` indica
efeito aplicado à conta; `filtered`, entrada fora do escopo; `quarantined`, entrada
preservada sem aplicação válida. Os alertas são internos; `internal_outbox_pending`
não significa mensagens enviadas. O worker manual da V1 permanece intocado.

## Recuperação histórica com backup — procedimento e resultado parcial

### Resultado parcial confirmado pelo usuário em 03/12/2026

O JSON final retornou 103 rodadas, 23.784 entradas capturadas e consumidas,
857 pela via recente e 22.927 pela histórica, 870 posições/evidências repetidas,
filas zeradas e zero retentativas SQLite ou envios. As duas vias observaram como
maior ocorrência 09:48:52 de Brasília; a saúde foi encerrada às 09:49:05.
Esses horários são referências, não prova de completude ou medição de atraso exato.

Permaneceram duas faixas históricas ativas e duas lacunas, com duas rodadas/vias
históricas sinalizando falha. O componente AD encerrou normalmente, sem nova
consulta diária, como previsto para a mesma conta no mesmo dia. A captura e o
consumo funcionaram, mas a recuperação completa não está comprovada. O JSON do
backup não foi recebido; esse resultado não comprova por si só a cópia de segurança.

A revisão local reproduziu um possível falso positivo: XMLs de bookmarks com
atributos em ordens diferentes representavam a mesma posição, mas o limite era
comparado por texto no controlador. O adaptador foi corrigido para salvar o token
exato do limite quando reconhecer a mesma posição. Isso não prova que as duas
lacunas reais tenham essa causa. Não apagar ou reclassificar registros por hipótese.

O resumo de metadados posterior mostrou `upper_position_equivalent=false` nas
faixas históricas com checkpoint. Assim, não há evidência de que o defeito de
serialização explique essas duas lacunas. A faixa 1 não tinha checkpoint; a faixa
3 avançou 8.446 posições antes de entrar em `gap_recovering`. As faixas 2 e 5
permaneciam ativas com 9.284 e 7.936 posições, respectivamente, sem atingir seus
limites. O motivo antigo `position_not_retained` não permite distinguir retenção
de falha de localização da posição pela API. Não calcular eventos faltantes
subtraindo essas sequências: cada fluxo tem início e sobreposição próprios.

### Procedimento atual: continuar por dez minutos

Usar a versão atualizada em `C:\AlertAD-Test\v2`. O próximo bloco continua o
estado existente, faz backup antes de iniciar e reúne os resumos no final.

O usuário autorizou encerrar o worker manual da V1 para evitar duas recuperações
disputando o disco. Isso não confirma seu encerramento: antes do comando abaixo,
pressionar Ctrl+C somente na janela do `apply_and_start_origin_hml.ps1` e aguardar
o prompt retornar. Não parar nem alterar a tarefa de produção.

Atualizar `C:\AlertAD-Test\v2` com a pasta atualizada `services/alertad_v2`, sem
substituir ou apagar `C:\AlertAD-Test\v2-state`.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $pythonV2 = 'C:\AlertAD-Test\app\.venv\Scripts\python.exe'
    $runnerV2 = 'C:\AlertAD-Test\v2\scripts\run_hml.py'
    $escopoV2 = 'C:\AlertAD-Test\contas-escopo\contas-escopo.json'

    foreach ($arquivoV2 in @($pythonV2, $runnerV2, $escopoV2)) {
        if (-not (Test-Path -LiteralPath $arquivoV2 -PathType Leaf)) {
            throw "Arquivo necessario nao encontrado: $arquivoV2"
        }
    }

    $backupSaidaV2 = & $pythonV2 -B $runnerV2 --backup
    if ($LASTEXITCODE -ne 0) {
        $backupSaidaV2 | Write-Output
        throw 'Backup V2 nao confirmado. Recuperacao nao iniciada.'
    }
    $backupV2 = ($backupSaidaV2 -join [Environment]::NewLine) | ConvertFrom-Json
    $backupV2 | ConvertTo-Json -Depth 4

    & $pythonV2 -B $runnerV2 --duration 600 --scope $escopoV2 --recover-history --directory-accounts 1
    if ($LASTEXITCODE -ne 0) {
        throw 'Teste de recuperacao V2 falhou. Traga o ultimo JSON exibido.'
    }

    $relatorioV2 = [ordered]@{ backup = $backupV2 }
    foreach ($opcaoV2 in @('--health', '--recovery-summary', '--summary')) {
        $saidaV2 = & $pythonV2 -B $runnerV2 $opcaoV2
        if ($LASTEXITCODE -ne 0) {
            $saidaV2 | Write-Output
            throw "Falha na conferencia V2: $opcaoV2. Traga o JSON exibido."
        }
        $relatorioV2[$opcaoV2.TrimStart('-')] = ($saidaV2 -join [Environment]::NewLine) | ConvertFrom-Json
    }
    $relatorioV2 | ConvertTo-Json -Depth 12
}
```

O backup exige V2 concluída, locks exclusivos, identidades/esquemas reconhecidos
e reserva de disco. Usa SQLite Backup API com origem somente leitura e verifica
integridade das cópias. Cria destino exclusivo em `C:\AlertAD-Test\backups` e
manifesto de conclusão com hashes. Não migra ou altera os bancos de origem; não
abre o banco da V1. Interrupção pode deixar cópia parcial sem manifesto completo;
isso não é backup confirmado. Não copiar esses bancos para Git ou para a conversa.

A execução termina após dez minutos e a rodada em andamento. A consulta AD da
mesma conta pode ter `password_queries=0`, pois sua tentativa diária já está
persistida. Não é necessário aguardar 65 minutos: a janela real de desbloqueio
será uma validação distinta. Não há consumidor de envio externo.

Trazer o objeto final, com backup, saúde e resumos. Campos adicionais:

- `lane_captured_entries`: novas evidências por via nesta execução.
- `source_failure_steps`: rodadas/vias que encontraram indisponibilidade ou lacuna,
  inclusive depois de recuperação; não representa eventos perdidos ou incidentes únicos.
- `latest_seen_occurrence_utc`: maior ocorrência observada em lote confirmado por
  via. É referência, não prova de cobertura ou medida exata da posição da fonte.
- `coverage.gaps`: lacunas persistidas. Se o Event Log já sobrescreveu o início,
  essa perda continua registrada mesmo após recuperar os registros restantes.
- `coverage.recovering_ranges` e `pending.recovery`: plano de captura histórica e
  fila de aplicação são coisas diferentes. Uma faixa pode estar capturada, mas
  ainda haver entradas para processar. Três minutos não garantem drenar tudo.

O histórico possui limite superior por bookmark, validado antes de ler. Se o
início não existir mais, a V2 recupera o trecho ainda retido sem ocultar a lacuna.
Se o cursor recente desaparecer, estabelece novo marco recente e conserva a
lacuna e o recorte recuperável. Nenhuma regra recria eventos já sobrescritos.
Não interpretar `context_complete=false` como falha isolada; a completude da hora
ainda exige prova própria, além da continuidade do recorte local.

## Conferir os limites e lacunas sem executar recuperação

Atualizar `C:\AlertAD-Test\v2` com `services/alertad_v2` atualizada e executar,
com a V2 concluída:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $pythonV2 = 'C:\AlertAD-Test\app\.venv\Scripts\python.exe'
    $runnerV2 = 'C:\AlertAD-Test\v2\scripts\run_hml.py'
    $summaryV2 = 'C:\AlertAD-Test\v2\src\alertad_v2\recovery_summary.py'

    foreach ($arquivoV2 in @($pythonV2, $runnerV2, $summaryV2)) {
        if (-not (Test-Path -LiteralPath $arquivoV2 -PathType Leaf)) {
            throw "Arquivo necessario nao encontrado: $arquivoV2"
        }
    }

    & $pythonV2 -B $runnerV2 --recovery-summary
    if ($LASTEXITCODE -ne 0) {
        throw 'Resumo de recuperacao falhou. Traga o JSON exibido.'
    }
}
```

O comando exige V2 parada e lock exclusivo, usa SQLite somente leitura e limite
de dois segundos para consultar metadados. Lista até 200 faixas, sem nomes de
origem, IDs de contas, conteúdo de eventos ou valores de bookmarks.

`upper_token_equal` compara o token textual; `upper_position_equivalent` verifica
a equivalência de bookmarks Windows sem exibir seus valores. Uma divergência entre
os dois ajuda a identificar o defeito de serialização, mas não repara nem apaga
dados. `checkpoint_sequence` conta posições daquele fluxo, não tamanho da faixa
restante ou logins únicos. Motivos antigos podem continuar genéricos porque a
versão anterior não persistia sua distinção. Os novos motivos são preservados,
inclusive pela fronteira de subprocesso, sem mensagens nativas sensíveis.

Durante a continuação, `capturing_with_gaps` significa que não há mais faixas de
captura histórica pendentes, mas há lacunas no histórico. Isso não apaga lacunas
nem declara contexto completo. O estado continua `recovering` se restarem
faixas e não houver falha prioritária na rodada. Ao concluir a janela, o estado
principal volta a `stopped`. A duração de dez minutos não garante drenar tudo.
