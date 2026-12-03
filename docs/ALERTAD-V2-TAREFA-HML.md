# AlertAD V2 — tarefa contínua de HML

## Início confirmado no Rigel

### Retomada após atualização confirmada

Conferência posterior somente leitura, fornecida pelo operador: o backup `antes-atualizacao-v2-20261203-150118-b687cf4b` continha 23 alertas de autenticação/bloqueio; a base atual tinha 27. Nenhum alerta antigo ausente ou alterado. Os quatro novos eram duas tentativas após bloqueio, um crítico e um preventivo. Nenhum grupo com repetição nova de conta, tipo e horário original foi identificado. O resultado não comprova correlação de eventos distintos nem abrange os avisos de senha, armazenados separadamente. Os demais itens de continuidade ficaram a cargo do dono do Sentinel, conforme orientação do usuário.

Em 03/12/2026, o operador parou a tarefa V2, confirmou ausência dos processos HML e backup offline de 64 arquivos, substituiu o código e confirmou a constante de aviso após sete dias antes de reiniciar. Às 15:14:21 de Brasília, a nova execução apresentava 7.180 entradas capturadas/consumidas (1.019 recentes e 6.161 recuperadas), filas zeradas, nenhuma faixa pendente, zero lacunas registradas e continuidade do recorte observado. Sem falhas da fonte ou contenção na captura; executor AD ativo, seis retentativas SQLite sem crescimento desde a leitura anterior, zero novas consultas nesta execução e 18 intenções internas retidas. Publicação atualizada e zero envios. A leitura comprova retomada e escoamento retido; não prova isoladamente ausência de alertas duplicados, completude anterior à retenção ou funcionamento do transporte externo. `context_complete` permanece falso.

### Recuperação retida concluída

Às 14:03:20 de Brasília de 03/12/2026, a mesma execução iniciada às 11:49:53 confirmou `status=capturing`, 627.395 entradas capturadas/consumidas (36.751 recentes e 590.644 históricas), filas zeradas, nenhuma faixa pendente ou lacuna registrada e `source_contiguous=true`. Sem falhas da fonte, contenção no caminho de captura ou envios. AD: 83 consultas de validade, sete de bloqueio, nenhuma falha e 37 retentativas por contenção; publicação atualizada. Última ocorrência recente observada às 14:03:01, cerca de 19 segundos antes da referência, sem prova de latência máxima. A continuidade declarada cobre o recorte observado, não dados anteriores à retenção nem a completude do encaminhamento dos DCs. `context_complete=false` permanece; não constitui aceite produtivo ou teste de recuperação após reinício.

Em 03/12/2026, às 11:50:41 de Brasília, a saída fornecida pelo usuário confirmou heartbeat atual, modo sem envio externo, leitor ativo e publicação atualizada. Foram capturadas e consumidas 5.435 entradas: 320 recentes e 5.115 históricas, com filas zeradas e nenhuma falha de fonte ou retentativa SQLite. O evento recente mais novo observado era de 11:50:32, cerca de dez segundos antes da referência; isso não comprova latência máxima ou cobertura integral. A recuperação tinha uma faixa ativa e nenhuma lacuna registrada nessa base. O executor AD tinha 83 contas selecionadas, 11 consultas de validade e uma de bloqueio, sem falhas; a rodada ainda estava em andamento. Stderr vazio. Confirmação de início funcional, não aceite de estabilidade prolongada.

Preparado em 03/12/2026. O modo contínuo foi validado com fonte simulada; os dez testes do runner passaram e o inicializador passou na análise de sintaxe PowerShell. A instalação no Rigel ainda depende do operador. Não há transporte Graph neste runner.

## Copiar código

Copiar o conteúdo atualizado de `services/alertad_v2` do workspace para `C:\AlertAD-Test\v2` no Rigel, preservando `scripts` e `src`. Não basta copiar somente o runner: a integração requer os módulos atuais. Não copiar bancos ou resultados locais. Preservar `C:\AlertAD-Test\v2-state`, que contém os pilotos anteriores. O novo perfil utiliza `C:\AlertAD-Test\v2-integrated` e não migra o histórico anterior.

Antes de iniciar, encerrar apenas execuções manuais de HML e desabilitar a tarefa HML antiga para não haver duas homologações simultâneas. Preservar `AlertAD-Production` e a tarefa de sincronização de escopo. Se já houver dados integrados, com esse worker parado executar backup:

```powershell
& 'C:\AlertAD-Test\app\.venv\Scripts\python.exe' -B 'C:\AlertAD-Test\v2\scripts\run_hml.py' --profile integrated --backup
if ($LASTEXITCODE -ne 0) { throw 'Backup nao confirmado; nao iniciar a tarefa.' }
```

## Criar tarefa no Agendador

Nome: `AlertAD-V2-HML-Continuous`. Usar a identidade aprovada para HML, com leitura de ForwardedEvents e AD, leitura do código/escopo e modificação nos diretórios de estado e logs de HML. Não conceder acesso aos bancos produtivos para esta etapa. Selecionar execução com usuário conectado ou não; se necessário, o operador informa a senha somente na interface do Agendador.

Disparador: ao iniciar o sistema, com atraso de um minuto. Ação:

Programa:

```text
C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe
```

Argumentos:

```text
-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "C:\AlertAD-Test\v2\scripts\run_hml_scheduled.ps1"
```

Iniciar em:

```text
C:\AlertAD-Test\v2
```

Configurações: permitir execução sob demanda; se falhar, reiniciar a cada um minuto, três tentativas; não interromper após um prazo; se já estiver em execução, não iniciar nova instância. Não configurar repetição periódica: o processo é contínuo. A política de logon da identidade pode exigir configuração administrativa; não foi alterada por esta entrega.

## Iniciar e conferir

Executar uma vez pelo Agendador ou pelo bloco:

```powershell
Start-ScheduledTask -TaskName 'AlertAD-V2-HML-Continuous'
```

Após cerca de um minuto, coletar a conferência completa:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz'
    Get-ScheduledTask -TaskName 'AlertAD-V2-HML-Continuous' | Select-Object TaskName, State
    Get-ScheduledTaskInfo -TaskName 'AlertAD-V2-HML-Continuous' | Select-Object LastRunTime, LastTaskResult
    & 'C:\AlertAD-Test\app\.venv\Scripts\python.exe' -B 'C:\AlertAD-Test\v2\scripts\run_hml.py' --profile integrated --health
    if ($LASTEXITCODE -ne 0) { throw 'Falha ao consultar saude V2.' }
    $logsHmlV2 = Get-ChildItem -LiteralPath 'C:\AlertAD-Test\logs\v2' -File
    foreach ($sufixoHmlV2 in @('-stdout.jsonl', '-stderr.txt')) {
        $ultimoLogHmlV2 = $logsHmlV2 | Where-Object { $_.Name.EndsWith($sufixoHmlV2) } | Sort-Object Name -Descending | Select-Object -First 1
        if ($ultimoLogHmlV2) {
            Write-Output $ultimoLogHmlV2.FullName
            Get-Content -LiteralPath $ultimoLogHmlV2.FullName -Tail 10
        }
    }
}
```

Esperado: tarefa Running, heartbeat atual, `stale=false`, modo `hml_no_external_delivery`, zero mensagens externas. `recovering` é normal enquanto houver histórico; acompanhar avanço recente e filas. `0x41301` significa tarefa ainda em execução. Running sozinho não prova saúde. Se falhar, trazer saúde e últimos logs; não limpar banco/checkpoints.

Para encerrar a HML agendada:

```powershell
Stop-ScheduledTask -TaskName 'AlertAD-V2-HML-Continuous'
```

O encerramento pelo Agendador pode ser abrupto; heartbeat passa a ficar antigo. Não remover arquivos de lock manualmente. A retomada usa os checkpoints persistidos. A interface Sentinel continua exigindo instância web de HML e habilitação explícita do adaptador, conforme o roteiro integrado; iniciar esta tarefa não altera o site produtivo. Retenção automática dos logs ainda não está implementada; acompanhar espaço durante a HML.
