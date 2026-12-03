# Monitoramento de contas — pacote consolidado

O parâmetro existente `-AccountScope` habilita todas as funções abaixo no mesmo
worker. Sem inventário, o fluxo de grupos continua operando como antes. Não há
novo serviço, dependência Python ou tarefa agendada para cada tipo de evento.

## Escopo e identidade

Somente contas habilitadas do inventário efetivo: usuários da OU de sistemas e
administradores, com exclusão de logistica01–03. A lista é atualizada a cada ciclo.
O banco mantém também as contas sem atividade para permitir consulta da lista
completa; contas retiradas do inventário ficam inativas, preservando seu histórico.

Um SID válido é a identidade principal. Sem SID ou com S-1-0-0, a conta precisa
corresponder a um alias único do inventário: SAM com domínio conhecido, UPN
completo ou nome qualificado. Para 4768/4771/4776 sem domínio, o computador de
origem deve pertencer ao domínio DNS do inventário. Nomes ambíguos, domínios
estranhos e SIDs fora do escopo são filtrados, sem consulta ambígua ao AD.
O sincronizador inclui domínio DNS e NetBIOS; inventários anteriores podem
inferir esses nomes pela OU. Inventário inválido pausa a coleta sem perder cursor.

## Eventos e contagem

- 4624: logon bem-sucedido; não significa necessariamente login interativo.
- 4625: falha de logon, incluindo Status/SubStatus.
- 4768: solicitação de TGT; sucesso ou falha pelo Status.
- 4771: falha de pré-autenticação Kerberos.
- 4776: validação NTLM; sucesso ou falha pelo Status.
- 4740/4767: registro de bloqueio/desbloqueio explícito.

Autenticações são persistidas com origem, IP, estação, tipo de logon, pacote,
códigos de resultado, horário UTC e horário de recebimento. Identidade nativa do
evento impede duplicar o mesmo registro reenviado pelo WEF. Eventos futuros em
mais de cinco minutos são colocados na quarentena operacional existente.
Negociação Kerberos 0x19 fica no histórico e não aumenta falhas.

A janela é móvel de uma hora, com início exclusivo e fim inclusivo. Duas falhas
geram aviso preventivo; três ou mais geram aviso crítico. O envio ocorre na
mudança de patamar, sem uma mensagem por falha adicional. A expiração da janela
permite novos avisos. Um sucesso não apaga o histórico da janela.

Não existe identificador universal da tentativa entre 4625, 4771 e 4776.
**O indicador usa a maior contagem de falhas por Event ID na janela, sem somar
protocolos.** Isso evita inflar os avisos pela soma de registros relacionados,
mas é uma medida conservadora, não uma contagem exata de tentativas únicas:
tentativas distintas distribuídas entre protocolos podem ser subestimadas.
São expostos também os totais por Event ID para consulta e auditoria. A cobertura
nas fontes continua determinando quais autenticações são observáveis.

Registros atrasados são armazenados, mas não fazem o estado retroceder nem
disparam avisos antigos. Contagens de consulta incorporam esses registros; novos
eventos atuais reavaliam o patamar. O banco preserva contagem e estado após reinício.

## Bloqueios e sinais

Três falhas não marcam a conta como bloqueada. O estado é atualizado por 4740,
4767 ou consulta AD após 65 minutos. São permitidas até duas consultas extras,
com intervalo de cinco minutos: três consultas por bloqueio, incluindo falhas
de comunicação. O contador é persistido no SQLite e sobrevive a reinícios.
Após o limite, as consultas cessam e o último estado continua visível; se o AD
confirmou bloqueio na última consulta, `lockout_checks_exhausted` indica o limite.
Indisponibilidade mantém `ad_unavailable` e nunca confirma desbloqueio. Um novo
bloqueio confirmado inicia outro ciclo; duplicados não reiniciam o contador.
A consulta nunca desbloqueia uma conta. Uma resposta antiga não sobrescreve um
bloqueio novo.

Decisão do responsável em 18/11/2026: a observação real da consulta após 65 minutos
não será exigida como etapa de homologação. O limite de três consultas foi
implementado localmente; a atualização do worker no servidor é uma etapa separada.

Tentativas posteriores a um bloqueio registrado são sinalizadas enquanto não há
evidência de desbloqueio. Essa associação não prova que a conta ainda estava
bloqueada no instante da tentativa, pois a expiração automática não gera 4767. Uma rejeição
4625/4776 com 0xC0000234 também comprova rejeição por bloqueio naquele evento,
sem afirmar o estado atual do AD. Kerberos 0x12 isolado é ambíguo. Eventos de
bloqueio/desbloqueio atrasados reconciliam as marcações já armazenadas.

Há sinais de IP público e falhas provenientes de três ou mais origens distintas
na janela. Um IP público não comprova ataque externo; a classificação não usa
geolocalização nem reputação. IPv4 mapeado em IPv6 é normalizado. IP ausente ou
inválido não é inferido. Bloqueio, desbloqueio, rejeição durante bloqueio e origem
pública geram avisos pela mesma fila; os dois últimos são limitados a um aviso
por conta e tipo em uma hora. Limiares preventivo/crítico têm avisos próprios.

O desbloqueio constatado por consulta tem origem explicitamente identificada e
Event ID interno 0: não se inventa um 4767 nem a hora/causa exata do desbloqueio.

## Histórico, sino e entregas

Alertas usam a fila existente com snapshot persistido, reserva de tentativa e
retentativas independentes por canal/destinatário. Dry-run persiste o histórico
e os alertas para consulta, sem criar entregas ou enviar mensagens.
O leitor de alertas e o adaptador do sino distinguem grupos de contas e preservam
as severidades warning, critical e info. A autorização existente é mantida.
A tela `/admin-logins` integra as abas Fortinet e Active Directory ao shell do
Sentinel, com consultas autenticadas somente leitura em `/api/admin-monitor/ad`.
Os históricos ficam separados e os detalhes das contas são carregados sob demanda.
O sino apresenta somente o tipo do alerta, a conta e os registros de falha da
hora anterior ao alerta. Esse total inclui os diferentes Event IDs armazenados;
o limiar de detecção continua usando a maior contagem por Event ID. IP, origem,
severidade e data/hora não são repetidos no corpo da notificação. O horário e
a criticidade permanecem nos metadados do sino. O link contém o SID e abre os
detalhes da conta ativa; contas fora do escopo recebem uma mensagem explicativa.
O resumo do sino não altera os snapshots completos ou as mensagens da fila Graph.
Para homologação local interativa, executar da raiz do Sentinel:

```powershell
.\venv\Scripts\python.exe scripts/preview_admin_monitor.py --port 5088
```

Abrir `http://127.0.0.1:5088/admin-logins?area=ad`. A aplicação de simulação é
isolada, usa somente contas e eventos fictícios e banco temporário, sem carregar
o ambiente corporativo. Os botões simulam falhas, bloqueio e avanço de 65 minutos
através do worker real. Nenhuma tarefa do Rigel é modificada. A autenticação e
a autorização da aplicação normal permanecem obrigatórias; a simulação não é
uma opção de bypass do servidor corporativo.

Consultas locais somente leitura, sem exigir `--dry-run`:

```powershell
.\.venv\Scripts\python.exe .\alertad.py accounts 'C:\AlertAD-Test\data\coleta-smoke.db' --limit 100 --offset 0
.\.venv\Scripts\python.exe .\alertad.py authentications 'C:\AlertAD-Test\data\coleta-smoke.db' --limit 100 --offset 0
.\.venv\Scripts\python.exe .\alertad.py lockouts 'C:\AlertAD-Test\data\coleta-smoke.db' --limit 100 --offset 0
```

`authentications` e `lockouts` também aceitam `--account-sid`. As consultas paginam até 500 registros
por página; usar offset para consultar toda a lista. `accounts` mostra contagem
do dia em Brasília, indicador da última hora, último evento, sinais e estado de
bloqueio com horário e erro de verificação. `status --dry-run` mantém a sintaxe
anterior e inclui totais de autenticações e contas monitoradas.

## Homologação e implantação

O novo pacote migra o esquema 5/6 para 7, preservando eventos, entregas, checkpoints
e histórico de bloqueios. A migração é transacional e recusa versões futuras.
O consumidor do Sentinel deve acompanhar a versão do worker ao usar o mesmo banco.
Não há reversão automática: restaurar conjuntamente código e backup do banco.
Retenção continua desativada até aprovação da janela real de replay.

O responsável confirmou a atualização integral da HML no esquema 7, incluindo
backup, Smoke e retomada contínua. Guia histórico mais recente e resultados
consolidados em [ALERTAD-ATUALIZACAO-HML.md](../../docs/ALERTAD-ATUALIZACAO-HML.md).
Validação local: 237 testes do núcleo, 45 testes Sentinel e percurso JavaScript
integrado aprovados. Aceite visual geral confirmado em 19/11/2026.

A publicação de produção segue PR revisado e integrado, seguido de git pull
pelo dono do Sentinel, conforme
[ALERTAD-INSTALACAO-PRODUCAO.md](../../docs/ALERTAD-INSTALACAO-PRODUCAO.md).
Não instalar por cópia de ZIP nem editar código no servidor. Troca de identidade
permanece fora desta entrega e Graph real fica com o outro administrador.

Referências: [4768](https://learn.microsoft.com/en-us/previous-versions/windows/it-pro/windows-10/security/threat-protection/auditing/event-4768),
[4776](https://learn.microsoft.com/en-us/previous-versions/windows/it-pro/windows-10/security/threat-protection/auditing/event-4776),
[4625](https://learn.microsoft.com/windows/security/threat-protection/auditing/event-4625).


## Validade de senhas — implementação local em 26/11/2026

A rotina é opcional e utiliza as mesmas contas habilitadas do inventário.
Consulta no AD o atributo calculado msDS-UserPasswordExpiryTimeComputed,
pwdLastSet e a indicação de senha sem expiração; não acessa o conteúdo da senha
nem fixa 90 dias no código. Troca obrigatória no próximo acesso é um estado
separado e não recebe um vencimento fictício.

- Uma tentativa de consulta por conta/dia civil de Brasília, no primeiro ciclo
  ativo do worker naquele dia. Falhas e reinicializações não causam nova tentativa
  no mesmo dia. Não há horário fixo de execução configurado nesta versão.
- Avisos prévios nos dias 14, 7, 3, 2 e 1, previstos somente para Teams.
- Depois do vencimento: aviso Teams diário com a quantidade de dias de atraso.
- E-mail na primeira confirmação da expiração de cada ciclo de senha.
- Sextas-feiras: um e-mail consolidado se houver contas ainda expiradas.
  O resumo cobre o e-mail inicial das contas nele incluídas, sem duplicar esse
  primeiro e-mail na sexta. Uma conta que expirar depois do resumo pode receber
  seu primeiro aviso separadamente.
- O sino mantém um aviso persistente por ciclo de senha, atualizando os dias.
  Uma troca confirmada na consulta diária encerra esse aviso e acompanha o novo
  prazo. Ver/limpar o sino não resolve a pendência.
- Consulta indisponível conserva a última validade no sino, marcada como
  desatualizada; não gera novos lembretes sem confirmação da consulta diária.
- Se o vencimento ocorrer depois da consulta do dia, a rotina pode reconhecê-lo
  pela data conhecida sem consultar novamente o AD.

Datas, último dia consultado e marcadores de envio usam chaves versionadas em
runtime_metadata. O esquema permanece 7; não há migração nova de tabelas.
A fila existente conserva suas retentativas de entrega; a deduplicação impede
recriar o mesmo registro em cada ciclo, não constitui garantia de envio externo
exatamente uma vez em falhas de comunicação com o provedor.

### Ativação e responsabilidade dos envios

A função fica desativada sem o parâmetro MonitorPasswordExpiry do launcher
(--password-expiry na CLI), que também exige AccountScope.
A ativação da consulta e do sino, sozinha, NÃO gera entregas por Graph.
A geração dessas entregas exige uma segunda opção explícita:
EnablePasswordExpiryDelivery (--password-expiry-deliveries na CLI).
Essa segunda opção deve permanecer ausente até revisão e ativação pelo dono
do Sentinel. Não alterar a tarefa de produção nem executar mensagens de teste
sem esse responsável. Canais e destinatários seguem a configuração existente,
sem criar grupos ou incluir novos destinatários automaticamente.

Validação local: testes de regra e fila SQLite temporária, diretório simulado e
interface/API locais. Nenhuma chamada real ao AD ou Graph e nenhuma mensagem
real enviada. Os testes reais de Teams/e-mail ficam exclusivamente com o dono.
A prévia local pode ser iniciada com scripts/preview_admin_monitor.py --password-expiry;
ela usa dados fictícios e nunca ativa entregas. Os controles permitem avançar
um dia e simular troca, reconhecida na próxima consulta diária.


### Apresentação na aba Active Directory

A validade permanece na mesma lista, em uma coluna antes de Situação: 87 Dias,
34 Dias, 12 Dias ou 01 Dia. Senhas vencidas mostram Expirada hoje ou Expirada há
NN Dias. Sem expiração, troca obrigatória, ausência de consulta e indisponibilidade
recebem textos próprios, sem atribuir um prazo fictício.

Os cards seguem Contas Monitoradas, OK, Bloqueio, Falhas de acesso, Atenção,
Senhas expiradas e Sem eventos. Roxo indica bloqueio, vermelho as falhas críticas
de acesso, amarelo atenção e rosa senha expirada, com suporte aos dois temas.
Atenção inclui duas falhas de acesso, prazo de senha de até 14 dias ou troca
obrigatória. Os filtros de validade e acesso podem se sobrepor; uma conta com
senha vencida e falhas críticas aparece nos dois filtros. Isso não soma eventos
entre protocolos nem transforma senha expirada em bloqueio de conta.

A data de vencimento e a última consulta válida ficam disponíveis no título da
célula. Detalhes e estado vazio abrangem as sete colunas, preservando a rolagem
interna e a paginação. Validação automatizada local aprovada; conferência visual
específica deste arranjo ainda pendente. Graph permanece sem ativação de entregas.


### Ordenação diretamente nos cabeçalhos

Os títulos da tabela são botões de ordenação. Primeiro clique: decrescente;
segundo: crescente; terceiro: restaura a ordem padrão de prioridade da situação.
As setas indicam o estado e aria-sort informa a direção às tecnologias assistivas.
São ordenáveis Conta, Sucessos hoje, Falhas hoje, Última origem, Validade e Situação;
O cabeçalho Falhas hoje ordena o total diário. Não existem seletores externos.

A ordenação é aplicada após o filtro e permanece ao consultar novamente os dados
ou trocar de filtro. Contas sem prazo conhecido ficam ao final ao ordenar validade,
nas duas direções. A nota explicativa sobre contagem diária e limiares foi retirada
da tela, preservando as regras de detecção. Regra, persistência, canais e bloqueio
de entregas reais não foram alterados por esse ajuste visual.

Validação local deste arranjo: 46 testes Sentinel aprovados e regressões do
JavaScript real com DOM sintético aprovadas, incluindo sete critérios, ciclo de
três estados, setas/aria-sort, filtros, persistência durante atualização e percurso
integrado de 48 requisições. Sem Graph real. Prévia atualizada em localhost:5107,
com dados fictícios e entregas desativadas; conferência visual ainda pendente.

Refinamento visual em 26/11: a célula inteira do cabeçalho funciona como controle de ordenação, sem caixa de botão interna, com seta permanente e destaque inferior quando ativa. Divisórias entre linhas e colunas preservadas nos dois temas. Botão secundário de falhas por hora removido do HTML; contagem horária preservada nos registros. Aceite visual pendente.

### Atualização manual de toda a página — 26/11/2026

O botão Atualizar consulta AD e Fortinet, independentemente da aba selecionada,
sem navegar para outra página. A troca de aba continua sem disparar coleta Fortinet.
Filtros e ordenação são preservados; a consulta manual recolhe os detalhes AD.

No AD, POST `/api/admin-monitor/ad-refresh` registra um pedido em uma chave fixa
de `runtime_metadata` (esquema 7). GET no mesmo caminho seguido do identificador
apenas acompanha seu estado. Ambos exigem sessão e permissão de operador.
O servidor web não executa PowerShell, não acessa o diretório e não inicia worker.
Somente o worker com `MonitorPasswordExpiry` realiza a consulta extra das contas
habilitadas no escopo, inclusive quando a rotina diária já consultou essas contas.
Não altera senha nem registra renovação por declaração do usuário: a retirada do
aviso depende da validade efetivamente retornada pelo AD.

A consulta extra não ingere/reprocessa autenticações, não antecipa verificações de
bloqueio e não chama geração ou envio de mensagens. Ao confirmar um novo ciclo de
senha, os lembretes desse novo ciclo ficam para a próxima rotina diária; consultas
manuais posteriores no mesmo dia também não os geram. Se o ciclo não mudou,
avisos automáticos futuros já previstos continuam habilitados e deduplicados.
A fila de entregas existente mantém seu funcionamento normal; a consulta manual
não reenvia nem cancela mensagens anteriormente enfileiradas.

Pedidos simultâneos compartilham um registro. Consultas concluídas há menos de
30 segundos são reutilizadas, com informação explícita na tela. O worker publica
sua disponibilidade; ausência de confirmação nos últimos cinco minutos impede
novo pedido. Há reserva de cinco minutos para recuperação após interrupção,
expiração do pedido após quinze minutos e espera de até dois minutos na tela.
Fim dessa espera não implica reenvio do pedido nem sucesso. Falhas de contas são
apresentadas como conclusão parcial, com validade indisponível na tabela.

No Fortinet, o botão reutiliza a coleta existente via FortiManager/FortiAnalyzer,
inclusive histórico, e substitui apenas o painel. A comparação com baseline e a
confirmação de remoções em duas coletas válidas consecutivas são preservadas;
uma coleta manual válida pode ser a segunda confirmação. Nenhuma regra de
offline foi alterada. Falhas de transporte preservam o painel anterior; respostas
com falhas de coleta indicam a limitação. O sino é relido sem gerar mensagens.

Nova exigência operacional: o site precisa gravar o pedido no SQLite e o worker
precisa estar atualizado e ativo. O acesso de leitura existente, isoladamente,
não permite esse pedido. Não criar/migrar o banco pelo endpoint web. Homologar
permissões de arquivo/diretório (incluindo WAL/SHM) com as identidades reais antes
da publicação. Os testes executados usam somente diretório fictício e SQLite
temporário; os canais reais continuam sob responsabilidade do dono do Sentinel.

Validação local desta alteração: 264 testes do núcleo e 49 testes Sentinel
aprovados; regressão JavaScript da atualização global e percurso integrado de
58 requisições aprovados. Cobertos confirmação de renovação, ausência de novas
entregas na consulta manual, repetição/reinício, rotina futura, erro parcial,
permissões dos endpoints e preservação dos filtros. Prévia em localhost:5107
reiniciada com dados fictícios; aceite visual e homologação real pendentes.

Atualização visual de 26/11: ordem dos cards Contas Monitoradas, OK, Bloqueio
(vermelho), Falha de Acesso (amarelo), Senhas Expiradas (roxo), Expira em breve
(rosa) e Sem Eventos. Cores aplicadas também às linhas e aos indicadores de
validade. Expira em breve reúne validade até 14 dias ou troca obrigatória;
avisos preventivos e críticos de acesso ficam no filtro Falha de Acesso,
preservando os limiares e as severidades do worker/sino. Regressões JavaScript
de filtros e ordenação e percurso integrado de 58 requisições aprovados.
# Resumo operacional e exceção de acesso — 30/11/2026

A conta cujo `SamAccountName` é exatamente `Fortinet` (sem distinção de maiúsculas)
não gera novos avisos `preventive`, `critical`, `after_lockout` ou `public_origin`.
A regra é aplicada antes da criação do alerta e de suas entregas, abrangendo sino
e canais Graph. Autenticações, contagens e checkpoints são preservados. Bloqueio,
desbloqueio e validade de senha continuam monitorados. A tela não classifica essa
conta em Falha de Acesso somente pelo volume de falhas. Alertas antigos e entregas
anteriormente enfileiradas não são apagados pela mudança.

O resumo da aba AD apresenta seis meses de alertas registrados, separados em
acesso, bloqueio e senha expirada, e duas listas compactas de contas com senha
expirada ou bloqueio, com acesso aos detalhes. A legenda usa marcadores coloridos.
A comparação usa o mês de Brasília e o
histórico persistido das contas atualmente habilitadas; não representa tentativas
únicas, contas únicas nem cobertura mensal garantida. A exceção também se aplica
à série de acesso. Zeros não comprovam ausência de ocorrências. O mês atual é
parcial. O intervalo de autenticações e a explicação de cobertura foram retirados
do resumo visual; os limites do histórico continuam documentados aqui.

Não há migração de esquema. É necessário atualizar o código do worker e reiniciá-lo
na janela autorizada para aplicar a exceção na geração de novos alertas; atualizar
somente a interface não altera o worker já em execução. Web e worker devem usar
a mesma versão. Desenvolvimento local validado com testes sintéticos; homologação
visual e implantação permanecem pendentes, sem envio real de Graph.

## Bloqueios transitórios do SQLite no worker contínuo

Durante a ingestão ou a manutenção, `SQLITE_BUSY` e `SQLITE_LOCKED` interrompem
somente o ciclo atual. O worker registra `database_busy` com a etapa e incrementa
`database_busy_retries`; aguarda o intervalo de consulta configurado e tenta no
próximo ciclo. Se a ingestão encontrar contenção, a manutenção desse ciclo é adiada.
O timeout SQLite permanece em cinco segundos; o lote lógico não é alterado.

A transação que falhou é revertida pelo store. O próximo ciclo relê o checkpoint
confirmado no banco, preservando os eventos anteriores e repetindo o evento cuja
gravação não foi confirmada. O contador de lidos pode incluir essas retentativas;
não representa eventos únicos persistidos. As retentativas do banco são distintas
das retentativas de envio e não iniciam entregas extras por si mesmas.

Erros de permissão, disco, esquema e outros erros SQLite continuam propagados.
O modo `--once` mantém a falha visível ao chamador; a inicialização anterior ao
loop não é coberta por essa recuperação. Não há troca automática para WAL,
migração, descarte de checkpoints ou tratamento novo do erro Windows 1734.

Consultas somente leitura também podem disputar acesso com o commit no modo de
journal tradicional. Evitar consultas longas sobre o banco ativo; preferir uma
cópia consistente para análises pesadas. A recuperação de contenção não identifica
o processo bloqueador nem garante que um backlog será recuperado antes da retenção
do Event Log. Validar a versão atualizada na HML antes de promover a produção.

## Métricas durante ciclos longos de ingestão

Enquanto processa eventos, o worker verifica um intervalo monotônico de 60 segundos
e publica `worker_metrics` sem esperar o término do backlog. A publicação ocorre
entre eventos, fora da transação, e reutiliza os contadores em memória, sem nova
consulta SQLite. As métricas ao fim de cada ciclo continuam presentes.

Esse acompanhamento não é uma thread de heartbeat: uma chamada de API ou gravação
que ainda não retornou pode adiar a próxima publicação. Os contadores não demonstram,
por si só, cobertura completa ou redução do atraso de ocorrência dos eventos.

## Consulta de múltiplas origens

O sinal `multiplas_origens` mantém o critério de pelo menos três origens distintas
na janela. A consulta interrompe a busca ao encontrar três valores não nulos,
preservando a preferência de IP sobre estação e os limites temporais anteriores.
Isso evita contar todas as origens quando o critério já foi satisfeito. Com menos
de três origens distintas, a janela ainda precisa ser examinada para confirmar o
resultado. Não há limite novo para eventos armazenados ou contagem de falhas;
regras de alerta, estado, índices e checkpoints permanecem iguais.
