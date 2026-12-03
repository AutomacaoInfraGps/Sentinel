# AlertAD V2 — políticas e leitura de AD

> Regra vigente revisada em 03/12/2026: sem aviso antecipado de senha. Somente senhas expiradas há pelo menos 7 dias entram no resumo único diário do Teams, com todas as contas elegíveis e seus dias de expiração. E-mail inicial por ciclo e resumo de sexta permanecem. Sino e gráficos mantêm registros por conta. Validade e expiração permanecem visíveis na tabela desde o início. Referências abaixo a intervalos 14/7/3/2/1 e Teams por conta documentam o desenho anterior, substituído por esta regra. O código local não atualiza automaticamente a HML instalada no Rigel.

## Etapa local de 03/12/2026

Implementadas e validadas com clientes simulados as agendas e intenções de aviso.
O armazenamento `DirectoryTasks` possui identidade própria e esquema 1, não
altera o journal de captura nem o banco de efeitos. O runner HML possui piloto
explícito opcional em executor separado. Nenhum cliente de envio foi implementado.

## Leitura real confirmada pelo usuário

Em 03/12/2026 o usuário confirmou `status=OK`, uma conta consultada, validade e
última troca disponíveis, `never_expires=false`, `must_change=false` e leitura
de bloqueio válida. Duração de 2,594 segundos, sem banco, worker ou mensagens.
Isso valida uma chamada do adaptador, não a agenda contínua ou todas as contas.

- Uma tentativa automática de validade por conta/dia de Brasília. Reinício não
  repete a tentativa; tarefas diárias de dias perdidos são canceladas em vez de
  formar uma fila de consultas atrasadas. Após falha, o estado fica indisponível.
- Pedido manual com identidade própria e alvos validados no escopo. Repetir o
  pedido não repete consulta; reutilizar a identidade com outros alvos é recusado.
  O resultado manual atualiza a validade, sem gerar avisos diretamente.
- Validade vem do AD; não é calculada somando 90 dias. Avisos em 14, 7, 3, 2 e
  1 dia usam datas de Brasília. A expiração é verificada pelo instante completo.
  O fuso inicial é UTC−3, aplicável ao contexto de 2026; alterações oficiais de
  horário exigem atualização dessa política.
- Após expirar, intenção de Teams diária com dias expirados, até mudar o ciclo
  da senha. E-mail inicial por ciclo e resumo por sexta-feira; o resumo cobre o
  e-mail inicial das contas nele incluídas, evitando dois e-mails naquela sexta.
- `never_expires` e `must_change` são estados explícitos, sem vencimento fictício.
- Bloqueio agenda uma consulta em 65 minutos. Persistindo bloqueio ou havendo
  indisponibilidade da consulta, até duas tentativas extras em intervalos de cinco
  minutos. Falha não equivale a desbloqueio. Confirmação de desbloqueio encerra a
  sequência; novo bloqueio invalida resultado de consulta da revisão anterior.
- Evidência antiga não sobrepõe observação AD mais recente. O estado registra a
  referência temporal da consulta, sem afirmar que uma observação vale para sempre.
- Em recuperação de consulta diária interrompida, a tentativa fica indisponível
  e não é refeita automaticamente no mesmo dia. Consultas de bloqueio podem ser
  retomadas. `recover_interrupted()` exige dono exclusivo e chamada no início.

Os registros `notices` são intenções de canal, não entregas. As marcas de ciclo
indicam planejamento idempotente, não confirmação de envio. O agendador processa
até 20 trabalhos por chamada e não mantém transação aberta durante a consulta.
Ele é de dono único. `DirectoryService` fornece thread de execução, conexão,
lock e heartbeat próprios, sem transação aberta enquanto espera o PowerShell.
A captura continua no seu executor e banco. O isolamento é de execução e
conexões dentro do processo HML; não é um serviço Windows nem um supervisor
independente do host. A consulta externa continua limitada pelo subprocesso.

A ponte lê até 100 estados de bloqueio por rodada do banco de efeitos, fecha a
conexão somente leitura antes de escrever tarefas e repete revisões com
idempotência. Confirmações AD ficam em `directory.db`, sem reescrever a evidência
de bloqueio no banco de efeitos. A projeção web futura deve considerar esses
estados e suas referências temporais. Comandos web e despacho ainda não estão
conectados.

Os 21 testes locais dessa etapa cobrem agenda, reinício, troca de senha,
idempotência, sexta-feira, indisponibilidade, estado antigo, timeout e parsing do
adaptador. Novos testes cobrem consulta AD esperando enquanto a captura gera
alerta, reinício sem repetir consulta diária, falha sanitizada, ponte idempotente,
exclusão entre executores e runner integrado com fonte e AD simulados. A suíte
completa tem 117 testes. Nenhum teste local consulta o AD.

## Validar o adaptador no Rigel

Copiar a versão atualizada de `services/alertad_v2` para `C:\AlertAD-Test\v2`.
O diagnóstico abaixo faz uma leitura real de uma conta habilitada do inventário,
com a identidade Windows da sessão. Descobre o PDC e consulta a conta via
`Get-ADUser`; não altera conta, senha, banco, tarefa ou serviço e não envia nada.
O worker manual da V1 pode continuar como está. A saída não contém nome de conta,
SID, IP, nome do DC, datas da conta ou credenciais.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $pythonV2 = 'C:\AlertAD-Test\app\.venv\Scripts\python.exe'
    $probeV2 = 'C:\AlertAD-Test\v2\scripts\probe_directory.py'
    $escopoV2 = 'C:\AlertAD-Test\contas-escopo\contas-escopo.json'

    foreach ($arquivoV2 in @($pythonV2, $probeV2, $escopoV2)) {
        if (-not (Test-Path -LiteralPath $arquivoV2 -PathType Leaf)) {
            throw "Arquivo necessario nao encontrado: $arquivoV2"
        }
    }

    & $pythonV2 -B $probeV2 --scope $escopoV2
    if ($LASTEXITCODE -ne 0) {
        throw 'Consulta AD V2 indisponivel. Traga o JSON exibido; nao altere workers ou permissoes.'
    }
}
```

O prazo do subprocesso é de 15 segundos. `expiry_available=false` pode ser válido
se `never_expires=true` ou `must_change=true`. A consulta conjunta precisa de
validade e bloqueio válidos; uma resposta parcial é recusada. Não há prompt de
senha nem leitura do `environment.json`. Trazer somente o JSON do diagnóstico.

## Piloto integrado de dois minutos — confirmado no Rigel

Em 03/12/2026 o usuário confirmou o encerramento normal dos dois componentes:
115 rodadas, 751 entradas capturadas e consumidas, filas zeradas, zero retentativas
SQLite e zero mensagens externas. O componente AD selecionou uma conta, executou
uma consulta de validade, registrou zero falhas e zero intenções de aviso.
Não houve consulta agendada de bloqueio nessa amostra curta. A última leitura
recente foi registrada às 09:26:16 de Brasília e o encerramento às 09:26:17.
Ficaram duas faixas históricas pendentes, sem lacunas registradas; histórico e
contexto completo continuaram desabilitados. Esse resultado não valida carga
prolongada nem as consultas agendadas de 65/5 minutos em contas reais.

Atualizar `C:\AlertAD-Test\v2` com a pasta `services/alertad_v2` atualizada.
Manter o worker manual da V1 como está. O piloto captura somente o recente,
mantém a recuperação histórica pausada e habilita AD para a primeira conta
habilitada por ordem de SID, sem imprimir a identidade. Os bancos da V1 não são
abertos. A V2 acrescenta somente `directory.db`, `directory.instance.lock` e
`directory-health.json` ao seu próprio diretório `v2-state`; não migra bancos.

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

    & $pythonV2 -B $runnerV2 --duration 120 --scope $escopoV2 --directory-accounts 1
    if ($LASTEXITCODE -ne 0) {
        throw 'Piloto integrado V2 falhou. Traga o ultimo JSON exibido.'
    }

    & $pythonV2 -B $runnerV2 --health
    if ($LASTEXITCODE -ne 0) {
        throw 'Nao foi possivel ler a saude da V2.'
    }
}
```

O padrão continua `--directory-accounts 0`: o runner não faz AD sem opção
explícita. O piloto aceita até cinco contas, mas este procedimento usa uma.
Essa limitação é do piloto, não da política de agenda.

Esperado: captura recente avança se houver entradas, fila não cresce de forma
persistente, status final principal e de `directory` iguais a `stopped`.
`directory.selected_accounts=1`, `query_failures=0` e `external_messages=0`.
A primeira execução deve ter `password_queries=1`; repetição no mesmo dia pode
ter zero porque a tentativa está persistida. `notice_intents` pode ser zero
ou positivo conforme o vencimento; não é contagem de mensagens enviadas.

O encerramento espera a consulta limitada em andamento, por até 17 segundos
adicionais. Falha ou heartbeat AD indisponível fica visível sem interromper a
captura durante a janela. Falha fatal do componente é sinalizada no resultado
final. Trazer o último JSON, sem bancos ou inventário de contas.

O uso de identidade/SID e propriedades está no contrato oficial de
[Get-ADUser](https://learn.microsoft.com/en-us/powershell/module/activedirectory/get-aduser?view=windowsserver2025-ps).
A validade consultada usa o atributo de vencimento da senha descrito pela
[Microsoft](https://learn.microsoft.com/en-us/windows/win32/adschema/a-msds-userpasswordexpirytimecomputed).
