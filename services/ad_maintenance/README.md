# Manutencao do Active Directory

Backend PowerShell 5.1/RSAT para consultas e manutencao do AD, com notificacoes
Microsoft Graph pelo Python do Sentinel. O servidor web nao importa nem ativa
estas rotinas. Sem `-Apply`, o executor registra simulacoes.

## Consultas e tratativas

| Rotina | Consulta e tratativa | Agenda |
| --- | --- | --- |
| Daily | Desabilita usuarios habilitados com pelo menos 90 dias de inatividade e acrescenta o motivo em Notes (`info`), preservando as anotacoes existentes. Alerta sobre Pager vazio ou composto apenas por espacos. Nao modifica Pager. | `DailyTime`, exemplo 08:00 |
| ComputerInactivity | Exclui computadores com pelo menos 90 dias de inatividade. | Executada depois de Daily pelo agendador |
| Computers | Trata filhos diretos de `Regionais/Computadores` e nomes `DESKTOP-*` no dominio inteiro. Todos os casos geram relatorio somente para Infra. | 12:30 |
| Monthly | Prepara o resumo do mes anterior no dia 01 e retoma entregas pendentes. Inclui somente desativacoes e exclusoes por inatividade. | `MonthlyTime`, exemplo 08:00 |

Inatividade usa `lastLogonTimestamp`, comparando datas no fuso local, sem considerar
o horario. Valor ausente, zero ou futuro nao autoriza alteracao por inatividade.
O atributo e replicado e pode estar defasado; nao equivale a uma consulta de todas
as autenticacoes. Veja a [documentacao Microsoft](https://learn.microsoft.com/en-us/troubleshoot/mem/configmgr/discovery/lastlogontimestamp-not-accurate).

Nome regional segue `^[A-Z]{3}-[A-Z0-9]{6}$`, configuravel. Nome Microsoft exige
`DESKTOP-` e sete alfanumericos, sem diferenciar maiusculas/minusculas. A exclusao
por nome depende somente de `whenCreated` com **mais de seis horas**, em UTC;
seis horas exatas ainda aguardam. Essa carencia tambem e respeitada pela rotina
de inatividade para nomes Microsoft. Data de criacao inconclusiva bloqueia a
exclusao por nome e gera alerta para Infra.

Computers le os computadores uma vez por dominio e seleciona a uniao sem
duplicidade. A pasta central e descoberta diretamente abaixo de Regionais,
por nome e nivel, seja OU ou conteiner. Ausencia ou ambiguidade interrompe a
coleta. A pasta Computers da raiz nao e usada como alternativa. Nao ha consulta
remota individual as estacoes, RSoP ou CIM, nem verificacao de GPO aplicada.
O script solicita revisao e movimentacao a Infra; nao move objetos.

## Destinatarios da V1 e escopo adiado para V2

**Instrucao para implantacao:** configurar somente `InfraEmails` como destinatario
dos relatorios e alertas via Graph. A V1 funciona inteiramente no backend, sem
frontend, baseline, encaminhamento ao suporte regional ou decisao administrativa.
Nao configurar `BaselineAdminEmails`, grupos de suporte ou comandos da pasta v2
nas tarefas de producao desta versao.

A consulta de `Regionais/Computadores` permanece ativa para identificar maquinas
pendentes. Infra recebe um relatorio por dominio e realiza a analise e a tratativa
operacional. Os nomes Microsoft continuam com a regra de exclusao apos mais de
seis horas, e as demais regras de inatividade, protecoes e limites permanecem.

O codigo da baseline por SID/Security, comparacao de suporte e decisoes auditadas
foi preservado em [v2](v2/README.md) para uma proxima versao. A V1 nao consulta
grupos ou permissoes regionais, nao publica baseline e nao aplica decisoes salvas.
Arquivos de estado antigos sao preservados, mas nao participam do encaminhamento.

## Configuracao

1. Copie `config.example.json` para `config.local.json`, ignorado pelo Git.
2. Configure todos os dominios desejados, com um DC gravavel explicito por
   dominio. Dominios nao listados nao entram na execucao operacional.
3. Preencha somente `InfraEmails` e os canais `email`/`teams`.
   Ajuste as exclusoes por OU/GUID e revise os limites de lote.
4. Use uma gMSA com direitos delegados para ler os atributos,
   desabilitar usuarios elegiveis e excluir computadores elegiveis.
5. Prepare um diretorio de estado privado, fora da pasta estatica e do codigo:

```powershell
.\Initialize-PrivateState.ps1 -StatePath C:\Sentinel\instance\ad-maintenance `
  -ServiceAccount 'DOMINIO\conta$'
```

O inicializador permite acesso somente a gMSA, SYSTEM e administradores.
Scripts, configuracao, Python, ambiente e caches de autenticacao devem estar
protegidos contra escrita de usuarios comuns. Os relatorios de diagnostico
tambem recebem ACL privada para o executor, SYSTEM e administradores.

Pastas Demitidos, Block_Rev_Acesso e Block_Rev_Acessos, com suas subpastas, sao
ignoradas. Objetos protegidos, `adminCount=1`, controladores de dominio e
exclusoes configuradas nunca sofrem mutacoes. Nenhuma protecao AD e removida.

`MaxChanges` e `MaxChangePercent` bloqueiam o lote inteiro se qualquer limite
for excedido. O padrao e 25 objetos e 5% por rotina. A populacao percentual de
Computers considera o total lido do dominio, nao apenas a uniao selecionada.
Uma releitura por GUID no mesmo DC revalida cada objeto antes de alterar.

## Diagnostico somente leitura

No diretorio deste modulo:

```powershell
# Projeto completo.
.\Test-AdMaintenance.ps1 -Server dc01.example.invalid

# Apenas usuarios: inatividade e Pager.
.\Test-AdMaintenance.ps1 -OnlyUsers -Server dc01.example.invalid

# Consulta unificada para Infra, sem inatividade de usuarios/computadores.
.\Test-AdMaintenance.ps1 -OnlyUnifiedComputers -Server dc01.example.invalid

# Somente filhos diretos da pasta central, sem propostas de exclusao.
.\Test-AdMaintenance.ps1 -OnlyReviewContainer -Server dc01.example.invalid
```

Sem `-Server`, o diagnostico descobre os dominios da floresta atual. Os modos
restritos sao exclusivos. Para distribuir um arquivo autonomo sem copiar o modulo:

```powershell
.\Build-ReadOnlyTest.ps1 -Destination C:\Diagnostico\Testar-ProjetoAD.ps1
```

O diagnostico nao altera AD, envia mensagens ou cria tarefas. Os resultados
ficam em uma pasta nova, com resumo, falhas, tempos e CSVs. usuarios.csv e
computadores.csv incluem UltimoLogon e DiasInativos. acoes-propostas.csv traz
essas duas colunas para ambos os tipos de objeto. pagers-invalidos.csv separa
somente habilitados com Pager vazio; o valor do atributo nao e exportado.

Previas de alertas, mensal e agendamentos nao representam execucoes reais.

## Execucao operacional

```powershell
.\Invoke-AdMaintenance.ps1 -ConfigPath .\config.local.json `
  -StatePath C:\Sentinel\instance\ad-maintenance -Routine Daily
```

Rotinas aceitas: Daily, Computers e ComputerInactivity. Sem `-Apply`, registra
somente simulacoes. Use `-Apply -WhatIf` para conferir a aplicacao sem modificar
o AD nem enfileirar mensagens reais para envio posterior. `-Apply` sem WhatIf
habilita as alteracoes, sujeitas a ShouldProcess, limites e protecoes.

O executor usa bloqueio exclusivo no estado. actions.jsonl registra uma intencao
duravel antes da alteracao e sucesso somente depois do retorno. Resultado incerto
interrompe a execucao e impede repetir o objeto sem reconciliacao administrativa.
Somente apos conferir o estado real no AD, o administrador pode registrar
ReconciledNoChange para uma intencao comprovadamente sem alteracao. Nao converta
incerteza em sucesso por inferencia. Preserve backups do estado e os mecanismos
de recuperacao do AD usados pela operacao.

## Graph: configuracao pelo responsavel pelo Sentinel

O notificador reutiliza o carregador de ambiente/cofre e os provedores do
AlertAD V1. Nao requer credenciais em scripts, configuracao AD ou argumentos.
O responsavel deve configurar:

- InfraEmails e Channels no arquivo local; nenhum destinatario regional na V1.
- Ambiente/cofre do Sentinel acessivel pela identidade executora.
- E-mail: M365_TENANT_ID, M365_CLIENT_ID, M365_CLIENT_SECRET e M365_SENDER_UPN,
  com Mail.Send de aplicacao restrita ao remetente autorizado.
- Teams, quando habilitado: M365_DELEGATED_CLIENT_ID, remetente e cache delegado
  ALERTAD_TEAMS_CACHE_FILE. O fluxo reutiliza a autenticacao existente, sem abrir
  login interativo. Cache e segredos DPAPI precisam ser acessiveis pela conta.

InfraEmails precisa conter pelo menos um destinatario antes de preparar a fila
ou enviar. Configuracao vazia interrompe o notificador e preserva as entregas
pendentes; nao ha envio alternativo para grupos regionais.

```powershell
# Somente preparar entregas; nao envia.
python .\notify.py --config .\config.local.json --state C:\Sentinel\instance\ad-maintenance

# Depois de configurar o Graph, enviar as entregas pendentes.
python .\notify.py --config .\config.local.json --state C:\Sentinel\instance\ad-maintenance `
  --environment C:\Sentinel\environment.json --send
```

Simulacoes nunca entram na fila de entrega. Todos os avisos usam somente
InfraEmails, sem Cc regional. Entregas antigas ainda pendentes sao redirecionadas
a Infra; avisos de baseline sao descartados da fila de envio da V1. Entregas sao
deduplicadas por aviso, canal, destinatario Teams e parte.
Falhas ficam pendentes. Aceite Graph sem confirmacao local pode gerar duplicidade
na retomada. `--monthly` gera o resumo no dia 01 e permite retomar seus envios.

## Agendamentos

Register-MaintenanceTasks.ps1 recebe ConfigPath, StatePath, PythonPath,
EnvironmentPath e ServiceAccount em caminhos absolutos. Use `-WhatIf` para
conferir antes de registrar. Sem `-Apply`, as tarefas simulam e nao enviam.
Nao substitui tarefas existentes e nao guarda senha de gMSA nos argumentos.

Run-Scheduled.ps1 executa Daily e depois ComputerInactivity no horario diario;
Computers as 12h30; Monthly diariamente no horario configurado para gerar no
dia 01 e retomar entregas pendentes. Os horarios seguem o fuso local do Windows.
Nao ha ativacao automatica pela instalacao ou pelo servidor web.

## Testes locais

```powershell
powershell.exe -NoProfile -File .\tests\Rules.Tests.ps1
python -B -m unittest discover -s .\tests -p '*_test.py' -v
```

Os testes PowerShell verificam coleta V1, carencia, limites, releitura e diario,
alem das regras reservadas para V2 por importacao explicita nos testes. Os testes
Python simulam Graph.
Diagnosticos reais, configuracoes locais, caches, resultados e pacotes gerados
ficam fora do commit. Envios reais, registro de tarefas e mutacoes em producao
exigem a validacao operacional correspondente; nao sao executados pelos testes.
