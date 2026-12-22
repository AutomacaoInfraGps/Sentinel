# AlertAD V2 — revisão integrada

Entrega local de 03/12/2026. Este é o roteiro de continuidade consolidado; os guias anteriores preservam evidências dos pilotos e não precisam ser repetidos a cada ajuste.

## Resultado

A captura recente tem prioridade sobre a recuperação. Evidências e cursores são persistidos em lote; efeitos e intenções internas são idempotentes. O perfil integrado conecta esses dados ao Monitoramento de Admins, ao sino e ao botão Atualizar, reutilizando a tela aprovada. Nenhuma configuração de produção foi habilitada.

```mermaid
flowchart LR
  W[ForwardedEvents local] --> R[Leitor isolado]
  R --> C[Captura e cursores por lote]
  C --> Q[Filas recente e recuperação]
  Q --> E[Efeitos e alertas idempotentes]
  D[Executor AD independente] --> A[Validade e verificações]
  E --> P[Publicação web]
  A --> P
  P --> S[Tela e sino]
  S --> M[Pedidos manuais separados]
  M --> D
```

## Conjuntos de arquivos

| Conjunto | Responsabilidade |
|---|---|
| `services/alertad_v2/src/alertad_v2` | Captura durável, leitura isolada, recuperação, detecção, políticas AD, publicação e comandos manuais. |
| `services/alertad_v2/scripts` | Runner finito, diagnósticos, backup e validação consolidada. |
| `services/alertad_v2/tests` | Falhas, retomada, concorrência, limites, idempotência e integração simulada. |
| `scripts/preview_alertad_v2.py` e teste de integração em `tests/unit` | Cenário sintético com interface existente, sino, detalhes, exceção e renovação manual. |
| Documentação V2 | Arquitetura, evidências e critérios de continuidade. |

### Impactos nos arquivos compartilhados do Sentinel

- `services/alertad_monitoring.py`: conserva autorização e contratos existentes; seleciona V2 somente com configuração explícita. O padrão continua V1.
- `services/alertad_notifications.py`: integra o sino V2 e preserva alterações de grupos do feed legado, sem duplicar notificações de autenticação V1. Falha do feed legado é isolada.
- `services/alertad_v2_bridge.py`: novo adaptador para projeção, detalhes por conta, links do sino e pedidos manuais. Não inicia worker nem consulta AD.
- `static/admin_monitor/monitor.js`: apresenta saúde/indisponibilidade e respeita o prazo do pedido manual. Layout aprovado e lógica Fortinet preservados.
- `templates/admin_logins.html` e `static/admin_monitor/monitor.css`: acrescentam o ranking das cinco contas com mais alertas no mês atual, em barras por tipo, ao lado do gráfico mensal. O link abre os detalhes da conta. A métrica conta alertas, não contas distintas; bloqueios sucessivos geram contribuições separadas, enquanto replay não duplica. Backends sem o novo resumo mostram ranking indisponível, sem inferir totais.
- `.gitignore`: permite incluir os testes V2. Resultados, capturas e bancos locais permanecem fora da entrega.

Os ajustes anteriores em V1 para contenção SQLite, métricas e contagem de origens permanecem separados; não constituem migração V1→V2. Não foi alterado `web_config.py` nesta etapa.

## Regras comprováveis

Regra de validade revisada em 03/12/2026: não gerar avisos antecipados. Senha expirada só gera intenção de aviso a partir de 7 dias de expiração. Teams usa um único resumo diário de todas as contas elegíveis, com os dias de expiração de cada uma. Mantidos e-mail inicial por ciclo e resumo de sexta. Tabela, filtros e listas continuam mostrando vencimento e expiração desde o início. O sino e os gráficos mantêm registros por conta, com IDs estáveis e sem duplicar avisos legados que também estejam representados no resumo. A alteração de agrupamento está no código local e não foi aplicada automaticamente à HML em execução.

Contrato do resumo Teams: `channel=teams`, `kind=password_expired_summary`, chave idempotente por dia de Brasília e payload `accounts` com `account`, `cycle` e `expired_days`. Os registros individuais legados permanecem para histórico; o transporte Teams deve selecionar os resumos, sem reenviar aqueles registros individuais. Na projeção web, cada item do resumo representa o mesmo aviso lógico por conta/ciclo/dia, conservando a contagem dos gráficos e a identidade do sino. A renovação aparece nos resumos dos dias seguintes; atualizar manualmente não gera segunda mensagem do dia.

- Identidade Windows inclui computador de origem, canal, registro, ID e horário original. Deduplicação exata não é correlação entre protocolos ou entre registros diferentes de DCs diferentes.
- Falhas da hora usam a maior contagem por protocolo. Totais diários continuam contagens de eventos, sem promessa de redução como logins únicos.
- Negociação Kerberos `0x19` não incrementa falha/sucesso no processamento novo. A evidência bruta permanece; registros antigos não são reescritos automaticamente.
- Eventos atrasados não fazem o bloqueio regredir. Consulta AD iniciada antes de um novo bloqueio não invalida essa evidência como se fosse posterior.
- A exceção Fortinet suprime apenas avisos de falhas de acesso. Eventos, totais, bloqueio e validade permanecem acompanhados.
- Atualizar gera pedido idempotente. O executor consulta novamente a validade e reconhece renovação sem repetir intenções já registradas.
- Web lê publicação e detalhes; recebe gravação apenas no banco separado de comandos. Não consulta AD diretamente.
- Dados parados/publicação com falha são sinalizados, preservando os últimos registros conhecidos. Presença de registros não comprova cobertura contínua.

## Validação local concluída

Em 03/12/2026, o validador terminou com `status=OK`: testes V2/V1, contratos e permissões Sentinel, seis regressões JavaScript AD/Fortinet, volume integrado sintético de 50 mil eventos, whitespace e inspeção heurística de 72 arquivos candidatos. Não houve consultas corporativas, servidor real ou envio externo. A inspeção não identificou ocorrências pelos critérios aplicados; não é garantia contra todo dado sensível.

Comando reproduzível da raiz, usando o ambiente local do Sentinel e Node instalado:

```powershell
python -B services/alertad_v2/scripts/validate_release.py
```

Os testes usam fontes falsas, bancos temporários e Flask `test_client`. Incluem queda/commit, replay, ordem de chegada, janela móvel, lacunas, leitor isolado, contenção, prioridade ao recente e consultas diárias/manuais. A validação JavaScript usa DOM simulado; não substitui aceite visual. Resultados de execução não entram no commit.

## Um único ciclo posterior de HML

Não é preciso executá-lo agora. Antes, preparar a cópia atualizada da V2 e uma instância web de homologação: o histórico informa apenas site de produção. Não habilitar V2 nesse site para testar. Preservar a tarefa produtiva e o monitor de grupos; confirmar encerramento da recuperação manual V1 antes de disputar recuperação histórica.

O perfil integrado usa `C:\AlertAD-Test\v2-integrated`, separado de `v2-state`. Não copiar bancos do piloto para ele. O esquema de efeitos/AD integrado é 2/2; core continua 1/1, captura 3. Não há migração automática. Se já houver estado integrado, o bloco exige backup antes de iniciar. O ciclo tem teto de 15 minutos e pode terminar antes após escoar o histórico retido e estabilizar por 60 segundos. Os diagnósticos finais saem no mesmo bloco:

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
    if (Test-Path -LiteralPath 'C:\AlertAD-Test\v2-integrated\capture.db') {
        & $pythonV2 -B $runnerV2 --profile integrated --backup
        if ($LASTEXITCODE -ne 0) { throw 'Backup nao confirmado; HML nao iniciada.' }
    }
    & $pythonV2 -B $runnerV2 --profile integrated --duration 900 --scope $escopoV2 --directory-all --recover-history --until-recovered --settle-seconds 60
    if ($LASTEXITCODE -ne 0) { throw 'Ciclo interrompido; preservar a saida e os arquivos de saude.' }
    foreach ($diagnosticoV2 in @('--health', '--summary', '--recovery-summary')) {
        & $pythonV2 -B $runnerV2 --profile integrated $diagnosticoV2
        if ($LASTEXITCODE -ne 0) { throw "Falha no resumo: $diagnosticoV2" }
    }
}
```

Esse bloco faz AD real somente quando executado pelo operador. Não contém envio de mensagens. `duration_elapsed` significa fim do prazo; `retained_recovery_drained` confirma escoamento retido e estabilização. Lacunas anteriores não desaparecem.

Na instância web HML, habilitar explicitamente `alertad_v2.enabled=true` e `alertad_v2.state_dir` com o caminho absoluto integrado; alternativamente `SENTINEL_ALERTAD_V2_ENABLED=true` e `SENTINEL_ALERTAD_V2_STATE_DIR`. Nenhuma configuração operacional foi aplicada. A identidade web precisa ler publicação, saúde, efeitos e rotinas AD e modificar somente `web_commands`; o worker modifica seu estado. Nenhuma ACL foi aplicada por esta entrega.

No mesmo ciclo conferir tela, sino e uma atualização manual de validade. Critérios: recentes avançam sem aguardar histórico; filas drenam; efeitos/avisos não duplicam; renovação aparece; exceção Fortinet preserva totais; falhas ficam visíveis; zero envio externo. Se o prazo terminar com recuperação pendente, registrar sem declarar aceite.

## Evidência nativa e limites

O piloto de dez minutos recebido em 03/12 confirmou 61.615 entradas capturadas/consumidas, zero fila final, zero falhas da fonte e contenção. Acumulado: 87.281 efeitos, 56 contas, dez intenções internas, uma faixa histórica ativa e duas lacunas antigas. A causa dessas lacunas não foi comprovada. Não é benchmark de produção ou aceite da nova integração web.

A retenção de conteúdo bruto processado (48 horas) e detalhes de autenticação (sete dias) está descrita em [Retenção](ALERTAD-V2-RETENCAO.md), com limpeza automática em lotes e comando offline. Identidades, alertas, bloqueios e agregados são preservados; compactação física, retenção de backups e logs são manutenções separadas.

Ainda faltam migração/importação de histórico para o perfil integrado, supervisor independente, serviço produtivo e transporte externo. `context_complete` permanece falso; alertas publicados limitam-se a 500, detalhes a 100 por página e offset de 10 mil. Testes Graph continuam exclusivos do responsável autorizado.
