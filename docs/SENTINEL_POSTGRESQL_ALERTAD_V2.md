# Migracao Alerta AD V2

V1 foi ativado em PostgreSQL exclusivo no Rigel em 28/12/2026. Este pacote nao
repete sua carga nem altera seu worker. V2 ainda opera nas fontes anteriores.

## Fronteira do V2

| Banco atual | Schema/app | Tabelas | Colunas originais |
| --- | --- | --- | --- |
| capture | 3 / 0x41445632 | 6 | 33 |
| effects integrado | 2 / 0x41444532 | 12 | 53 |
| directory integrado | 2 / 0x41445432 | 9 | 39 |
| commands | 1 / 0x41444332 | 2 | 10 |

Sao 29 tabelas e 135 colunas. Captura/ack de trabalho, efeitos idempotentes,
diretorio e mailbox formam uma fronteira; nao cortar um banco isoladamente.
Escopo/configuracao, health/publicacao, locks e leitores tambem precisam ir para
o caminho SQL. Tabelas vazias nao dispensam seus futuros escritores da migracao.
Outro candidato core/schema 1 nao deve ser confundido com o integrado configurado.

O contrato services/alertad_v2_schema.py e o DDL 063 sao reproduzidos por
tools/manual/build_alertad_v2_model.py a partir de quatro bancos sinteticos novos.
So a geracao local importa construtores de stores; o auditor nativo importa o
contrato estatico, sem inicializar worker, construtor SQLite ou aplicacao web.

## Conferencia e modelo isolado

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_alertad_v2_model.ps1'
}
```

Executar na conta Windows da web. Usar a senha SQL sentinel_admin nos prompts.
O primeiro retorno confere somente os quatro caminhos do root V2 configurado
no console. Cada banco e aberto URI mode=ro/query_only/trusted_schema=OFF, com
authorizer e orcamento de dois segundos, sem immutable=1. Compara app/version,
colunas/defaults/PK/FK, SQL de tabelas e indices; recusa tabelas/views/triggers ou
indices inesperados em vez de descarta-los. Nao consulta payloads de historico,
nao executa COUNT de milhoes de registros e nao recalcula filas. Le apenas schema,
sqlite_sequence e os dois contadores declarados de recent/recovery. Arquivos nao
podem ser UNC, reparse, hard links ou exceder o limite ja adotado de 16 GiB/banco.
SQLite ainda pode fazer bookkeeping de leitura; nenhum DML da origem e autorizado.

O relatorio informa tamanhos e espaco livre para dimensionar a futura transferencia.
Le health.json limitado, exportando somente indicadores de status/recencia; isso
nao prova saude end-to-end. Acoes e comandos de processos passam por memoria/stdin,
sem execucao/exportacao. Compara runner/wrapper com a copia do repositorio e perfil
integrated/core com o root configurado. Perfis ambiguos/dinamicos e codigo divergente
ficam desconhecidos. Conta da tarefa e comparada por SID, mas nao se presume a
associacao tarefa/processo nem o ambiente ou todos os modulos efetivamente carregados.
Nao sao exportados contas, caminhos operacionais, comandos, payloads ou bookmarks.

Se a origem passar, o wrapper cria um banco template0 novo com prefixo
sentinel_alertad_v2_model_<data_hora>, somente no PostgreSQL Sentinel/5433 e
E:/Sentinel/PostgreSQL/data. Aplica 063 exclusivamente nele. O DDL recusa sentinel
e qualquer outro banco, e o transporte exige identidade sentinel_collector e
esse mesmo prefixo. Nenhuma selecao de backend ou pausa de tarefas ocorre.

O ensaio usa somente quatro fontes sinteticas temporarias, com UTF-8, tabs,
quebras de linha, literal \\N, nulos, rowids com lacunas e highwater de
autoincrement maior que o ultimo ingress_id. Confere COPY FROM e releitura COPY
TO de todas as celulas, reverte e exige todos os objetos de dados vazios.
Nao le nem congela os milhoes de payloads ativos do V2. Preservar o isolado ao
terminar ou falhar; nao repetir automaticamente.

## Transporte e semantica

Usa COPY por linha em transacao, com codecs int8/text explicitos na releitura;
nao usa fetchall/fetchmany sobre tabelas de payload nem forma um JSON/lista de
todo o historico. O buffer Python fica limitado a linhas com no maximo 4 MiB/celula
e 8 MiB/linha. Valores fora do contrato sao recusados, nunca truncados/coagidos.
O mecanismo segue a API documentada de
[COPY do psycopg](https://www.psycopg.org/psycopg3/docs/basic/copy.html).
A comparacao e integral, sem substituir dados por um hash.

source_order preserva cada rowid original; source_control/table_control guardam
versoes e highwaters. INTEGER vira bigint, textos permanecem text COLLATE C,
JSON/datas/tokens nao sao parseados ou reserializados pelo transporte. Mantem
CHECK, UNIQUE, FK e indices conhecidos. SQLite permite varios NULL em PK TEXT
nao declarada NOT NULL; o modelo usa UNIQUE nessas colunas e PK source_order,
preservando essa semantica em vez de rejeitar ou fundir essas linhas. INTEGER
PRIMARY KEY alias de rowid continua nao nulo e igual a source_order. Nenhuma
identity/sequence PostgreSQL e inicializada com max(id) ignorando sqlite_sequence.

O transporte atual e deliberadamente permitido apenas no isolado. A futura carga
real precisa de copias congeladas privadas com todos os escritores V2/web pausados,
comparacao integral e capacidade de disco/WAL conferida. Quatro snapshots abertos
separadamente na origem ativa nao sao um snapshot atomico entre bancos. Nao limpar
recovery, reenfileirar efeitos ou reconstruir payloads ja expurgados para facilitar
a migracao. outbox internal/pending nao significa mensagem externa pendente.

## Restante desta frente

Adaptar stores/transactions e leituras diretas, captura/efeitos/retencao,
diretorio/mailbox, estado de health/publicacao e escopo; conferir concorrencia,
recovery e reinicio. Depois, copia fresca/backup, carga e releitura integral,
selecao vinculada ao root efetivo, corte e aceite de UI/jobs. V1 continua SQL e
V2 continua funcional durante esses passos. Este modelo nao e ativacao de V2.

## Modelo confirmado no Rigel em 28/12

O retorno confirmou os quatro schemas (29 tabelas/135 colunas), root/perfil
integrated e codigo de entrada concordantes com a web. O teste de streaming
sintetico passou com rollback, mantendo vazio o isolado
`sentinel_alertad_v2_model_20261228_104901_436`. Nao repetir esse modelo.
Os arquivos reais somavam 16.578.342.912 bytes. Highwater 8.369.965 nao e uma
contagem de eventos; recent=0/recovery=186 eram contadores declarados pelo
produtor, sem reconto do historico. A transferencia real ainda nao ocorreu.

A conta Windows da tarefa V2 difere da web. Nao trocar essa conta para facilitar
o corte: conferir seu ambiente e acesso ao cofre SQL proprio antes da ativacao,
preservando os acessos AD existentes. Dois processos candidatos nao demonstram
dois workers duplicados; podem pertencer ao mesmo conjunto de processos. O
ambiente/modulos efetivamente carregados ainda nao foram comprovados.

## Nucleo SQL de captura e filas: somente copia sintetica

`services/alertad_v2_capture_sql.py` implementa os contratos de checkpoint,
append, pendencias e ack com os DTOs do V2, sem abrir SQLite. Aceita apenas
isolados `sentinel_alertad_v2_core_<data_hora>`, `sentinel_alertad_v2_recovery_<data_hora>`
e `sentinel_alertad_v2_effects_<data_hora>`;
exige sentinel_collector/5433 em cada
transacao. Nao ha selecao de producao, importacao pelo worker nem fallback.

Escritas usam READ COMMITTED e advisory lock transacional por captura; leituras
usam snapshot REPEATABLE READ, READ ONLY. Eventos, checkpoint, fila, prioridade
recent/recovery e contadores sao confirmados juntos. Replay do mesmo lote
recupera recibo sem duplicar; identidade com evidencia diferente ou cursor
antigo recusa todo o lote. Um erro depois da tentativa de commit e classificado
como incerto e nao dispara repeticao automatica. O replay explicito e ensaiado
para resolver uma perda sintetica do recibo apos commit.

O allocator respeita o highwater importado mesmo acima do maior ingress_id e
consome posicoes de duplicatas ignoradas como AUTOINCREMENT da origem. IDs
ficam limitados a int64 e esgotamento reverte o lote. Leituras/ack sao limitados
a 500 eventos; ack repetido nao decrementa novamente nem reenfileira evento.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_alertad_v2_capture_core.ps1' `
        -TemplateDatabase 'sentinel_alertad_v2_model_20261228_104901_436'
}
```

Usar a senha SQL sentinel_admin nos prompts. O wrapper confere template vazio
com EXISTS/LIMIT 1, sem COUNT de payloads. Cria uma nova copia do modelo vazio,
restringe CONNECT e aplica 064 somente nessa copia. O modelo aprovado permanece
intacto. Fixtures sao confirmadas apenas no novo isolado, que e mantido.

O ensaio cobre replay, conflito de checkpoint/evidencia, promocao de fila,
rollback integral apos falha intermediaria, ack atomico/idempotente, recibo
incerto, reabertura, recusa de recarga e disputa real entre conexoes PostgreSQL.
Tambem admite o lote maximo de 500 eventos sinteticos e informa sua duracao,
sem extrapolar esse resultado para o desempenho do historico real.
As outras 23 tabelas de dados permanecem vazias. Fontes, tarefas e V1/V2 reais
nao sao acessados ou reiniciados; nao ha consulta AD nem envio de alerta.

Os testes locais comparam recibos, filas e highwater ao journal SQLite original
e usam um double SQLite explicito para o transporte. Nao comprovam sintaxe,
permissoes ou concorrencia PostgreSQL; essas provas dependem do retorno nativo.
Recovery/streams, retencao, efeitos, diretorio, mailbox, web/health, escopo,
integracao do worker e ativacao continuam pendentes. Nao declarar o runtime V2
completo com base no nucleo de captura.

## Nucleo confirmado no Rigel; recuperacao e retencao SQL

O retorno confirmou o nucleo no isolado
`sentinel_alertad_v2_core_20261228_150253_044`: disputa entre conexoes,
checkpoint/eventos/contadores atomicos, rollback, ack e replay de recibo incerto
passaram. O lote sintetico de 500 eventos levou 1,551 s. Essa medida nao prova
capacidade para todo o historico nem dispensa afericao do runtime integrado.
Nao repetir o nucleo. Producoes V1/V2 e fontes reais permaneceram inalteradas.

O algoritmo RecoveryController agora recebe uma porta de persistencia opcional;
o default continua nas mesmas consultas SQLite, sem escolher SQL automaticamente.
O adaptador SQL usa a transacao/trava de captura para plano, streams, seeds e
lacunas. Restart transforma a cauda recente nao lida em faixa de recuperacao;
mudanca de geracao e bookmark perdido registram lacuna, nunca falsa continuidade.
BatchCollector reconhece uma indisponibilidade transitoria de armazenamento
confirmada sem commit e preserva o lote em memoria para retry sem reler a fonte.

A retencao SQL usa UPDATE em lote apenas do payload de captura concluida antiga
e DELETE apenas de detalhes antigos do tipo authentication. Preserva IDs,
digests, fila/checkpoints, detalhes de bloqueio, processed, alertas e outbox.
A nova tabela normalizada alertad_v2_retention_progress guarda limites,
cutoffs, cursores e contadores na mesma transacao da limpeza. Restart retoma
esse cursor; eventos inseridos alem do limite do sweep esperam a proxima
varredura. Nao usa VACUUM, reconstrucao de payload expurgado ou leitura integral
do historico. Cada lote limita selecao/alteracao a 250 registros por fonte
(configuravel 1..500), statement budget de 50 ms e checagem do orcamento local;
conexao e commit nao sao cobertos por essa checagem. Timeout reverte o lote e
reduz seu tamanho. Reserva inferior a 128 MiB impede limpeza. Recibo incerto
nao vira sucesso: o proximo passo reconcilia pelo cursor confirmado no SQL.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_alertad_v2_recovery_retention.ps1' `
        -TemplateDatabase 'sentinel_alertad_v2_core_20261228_150253_044'
}
```

O comando usa senha SQL sentinel_admin. Confere o template sintetico aprovado
com verificacoes limitadas, cria outra copia e aplica 065 somente em
`sentinel_alertad_v2_recovery_<data_hora>`. Os grants de UPDATE/DELETE sao para
essa copia, nao autorizacao de corte ou privilegios de producao. Nao reinicia
web, V1 ou V2 e nao abre arquivos SQLite reais nem consulta AD/envia alertas.

O ensaio usa fontes simuladas para plano atomico, reinicio, perda de bookmark,
troca de geracao, recuperacao de dados ainda retidos e disputa de captura apos
ler a fonte. Injeta rollback da limpeza, estouro de orcamento e perda de recibo
apos commit; confere retomada SQL e limites do sweep. O historico sintetico do
nucleo anterior e preservado no template. A nova copia permanece para diagnostico.
As comparacoes integrais em memoria deste ensaio sao limitadas as fixtures
sinteticas, nao ao historico operacional de milhoes de eventos.

Testes locais: 151 testes do SDK V2 e 20 de modelo/nucleo/recuperacao/retencao
passaram; o transporte usa double explicito. Sintaxe/permissoes e disputa
PostgreSQL desta etapa ainda dependem do retorno nativo. Efeitos, diretorio,
mailbox, health/publicacao, escopo, integracao e ativacao continuam pendentes.

## Recuperacao/retencao confirmadas; efeitos integrados SQL

O retorno nativo confirmou recuperacao e retencao no isolado
`sentinel_alertad_v2_recovery_20261228_155242_512`: plano/seed atomicos,
reinicio, lacunas, geracoes, disputa apos leitura da fonte, rollback/timeout,
recibo incerto, retomada de cursor e limite superior do sweep passaram.
Pendencias/identidades e demais tabelas foram preservadas. Nao repetir.
Producao, fontes reais e workers continuaram na selecao anterior.

O pacote seguinte reutiliza IntegratedEffects/EffectStore existentes. Nao
reescreve regras de protocolos, janelas, bloqueios, excecoes ou dia Brasilia.
`services/alertad_v2_effects_sql.py` substitui somente o armazenamento e aceita
exclusivamente o novo prefixo isolado effects, sentinel_collector e porta 5433.
O catalogo fechado de 36 consultas e gerado por
`tools/manual/build_alertad_v2_effect_queries.py` a partir dos statements das
regras. Consultas novas/desconhecidas recusam a transacao. INSERT/UPSERT usam
colunas explicitas, ordens internas monotonicamente alocadas e conflitos apenas
pela identidade de negocio; colisao do allocator nao pode suprimir um alerta.
As ordens existentes nao sao reescritas. Codecs de agregados numeric exigem
inteiros exatos, sem arredondamento. Parametros continuam vinculados, nunca SQL.

Escritores de efeitos tem lease transacional independente da captura. O ack
de captura acontece depois do commit dos efeitos; retry encontra processed e
nao repete alertas/contagens. A retencao passa a adquirir capture antes de effects
para coordenar sua futura execucao conjunta, sem inverter a ordem de travas.
Falhas posteriores a tentativa de commit permanecem incertas, sem retry cego.
Diagnosticos podem incluir somente SQLSTATE validado, nunca SQL/erro bruto.

Os metodos herdados que retornam colecoes diagnosticas limitam a consulta no
servidor a 5.001 linhas e recusam resultados acima de 5.000, em vez de truncar
ou carregar historico inteiro. Isso nao e um contrato final de paginacao HTTP:
leitores paginados de web/publicacao ainda precisam ser adaptados antes do corte.
Nenhum leitor, worker ou seletor de producao passa a usar esse store agora.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_alertad_v2_effects.ps1' `
        -TemplateDatabase 'sentinel_alertad_v2_model_20261228_104901_436'
}
```

Usar senha SQL sentinel_admin. O modelo vazio original e apenas template;
nao repete seu transporte nem os ensaios ja aprovados. Cria outra copia e aplica
066 somente em sentinel_alertad_v2_effects_<data_hora>. Os grants de escrita
sao para o isolado; nao alteram privilegios de producao. Nao precisa reiniciar.

O ensaio gera somente evidencia sintetica e cria uma referencia SQLite
temporaria com o algoritmo original. Compara integralmente as 12 tabelas a cada
cenario: protocolos, janela/replay, negociacao Kerberos, bloqueio/desbloqueio
atrasados, excecao, historico, escopo/quarentena, dia Brasilia e tick. Injeta
falha antes do commit, interrupcao entre efeito e ack e perda de recibo apos
commit. Confere disputa de efeitos, snapshot leitor durante escrita e somente
outbox internal/pending. Tambem mede um lote de 500 efeitos e compara seu
resultado com a referencia. Esses dados ficam no novo isolado; arquivos reais,
AD e envios externos nao sao usados.

Validacao local: 151 testes do SDK e 27 dos componentes SQL/modelo passaram,
com double explicito de transporte, parser PowerShell e SomentePlano. SQLSTATE,
permissoes, concorrencia e desempenho PostgreSQL desta etapa aguardam retorno
nativo. Diretorio, mailbox, escopo SQL, health/publicacao, paginacao, runtime
integrado e ativacao continuam pendentes. Nao declarar V2 migrado integralmente.

## Efeitos nativos aprovados; diretorio e mailbox do worker

O retorno do Rigel confirmou 066 no isolado
`sentinel_alertad_v2_effects_20261228_164654_388`: as doze tabelas conferiram
com a referencia SQLite, incluindo replay, contagens, bloqueios, interrupcao
entre efeito e ack, rollback e commit incerto. O lote sintetico de 500 efeitos
levou 4,183 s; essa medida nao estima o transporte do historico real de 17 GB.
Nao repetir o ensaio de efeitos. V1 SQL e V2 operacional foram preservados.

O proximo pacote herda IntegratedDirectoryTasks e CommandMailbox originais,
substituindo apenas a conexao e o limite transacional por SQL. O catalogo
fechado e gerado das consultas originais: 33 de diretorio e 12 de comandos.
As consultas que Mailbox.consume executa contra tasks ficam no catalogo de
diretorio, nunca no de comandos. Ordens de admissao usadas nas iteracoes e
desempate de comandos ficam explicitas com source_order. As identidades,
textos JSON e regras de data permanecem as mesmas.

Consultas ao AD continuam fora da transacao SQL; cada claim e conclusao tem
sua transacao. A conclusao exige token vigente e conta ainda no escopo; uma
revisao de bloqueio nova impede o resultado antigo de sobrescreve-la. Escritas
de diretorio e mailbox usam travas transacionais independentes; nao ha trava
de banco mantida enquanto o leitor consulta o AD. O hook de recuperacao de jobs
interrompidos continua restrito ao startup com ownership confirmado; o ensaio
simula esse reinicio, mas nao implementa ainda a posse multiprocesso do worker.

Pedidos manuais preservam heartbeat de 90 s, escopo exato, reuso/idempotencia,
limite de 128 pendencias e expiracao de 15 min. A admissao no diretorio e a
atualizacao da mailbox permanecem transacoes separadas, como no algoritmo
original; retry reconcilia pelo identificador, sem presumir atomicidade entre
esses dois passos. O resultado de commit perdido continua incerto ate releitura.
Os avisos de senha/bloqueio sao somente intencoes duraveis; nenhum envio e feito.

Colecoes de diretorio/comandos recusam mais de 10.000 linhas, sem truncamento.
O limite admite o escopo original de ate 10.000 contas; nao e uma API paginada.
Leitores de historico/publicacao e a alimentacao SQL de escopo continuam pendentes.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_alertad_v2_directory.ps1' `
        -TemplateDatabase 'sentinel_alertad_v2_effects_20261228_164654_388'
}
```

Usar senha SQL sentinel_admin nos prompts. O wrapper confere o template de
efeitos aprovado com consultas limitadas, copia para novo
`sentinel_alertad_v2_directory_<data_hora>` e aplica 067 somente nessa copia.
Nao carrega arquivos reais nem repete a carga dos efeitos. O template permanece
intacto. O ensaio usa sentinel_collector e seu DPAPI SQL existente, duas conexoes
para disputa/snapshot e referencias SQLite exclusivamente temporarias.
Compara integralmente nove tabelas de diretorio e duas da mailbox, injeta
rollback inclusive dos alocadores e perda de recibo apos commit. Confere dia
Brasilia, avisos de sexta-feira, pedido manual sem aviso extra, expiracao,
AD inconclusivo com tres tentativas, evento atrasado, mudanca de escopo e token
antigo. Captura, efeitos e seus controles anteriores devem permanecer iguais.

Este e um contrato do lado worker em isolado, nao liberacao de escrita para a
identidade web. Nao cria roles globais ou altera memberships. Os grants 067
estao limitados ao novo banco sintetico. Admissao web com privilegio minimo,
ownership/fencing, bridge de eventos SQL, health/publicacao, launcher e acesso
SQL da conta real do worker ainda precisam de integracao/prova antes do corte.
Nenhum worker, seletor ou processo de producao e alterado por este pacote.

Validacao local: 151 testes do SDK e 34 dos componentes SQL/modelo passaram,
incluindo os sete testes novos de diretorio/mailbox; parser PowerShell,
SomentePlano e diff --check tambem passaram. Validacao PostgreSQL 067 depende
do retorno do Rigel; os testes locais usam um double explicito de transporte e
nao substituem sintaxe/permissoes/concorrencia do servidor real.

## Diretorio/mailbox aprovados; leitores e publicacao SQL

O retorno do Rigel confirmou 067 em
`sentinel_alertad_v2_directory_20261229_075113_568`: onze tabelas conferiram
com a referencia, incluindo disputa/snapshot, claim durante consulta, mudanca
de escopo/token, expiracao, rollback e commit incerto. Captura e efeitos foram
preservados. Nao repetir essa etapa. V1/V2 de producao continuaram inalterados.

O pacote 068 acrescenta seis tabelas SQL na nova copia: identidade de schema,
head de escopo, versoes integrais do escopo, contas ativas por revisao,
health por componente e ultima projecao de painel. A assinatura, valores,
campos adicionais, contas desabilitadas e ordem do documento de escopo ficam
preservados no texto integral. A projecao de contas ativas usa exatamente
parse_scope/Scope originais; o leitor confere ambas. Revisoes antigas nao sao
sobrescritas. O espelho ativo e a versao original sao gravados na mesma transacao.

Runtime, diretorio e publicacao possuem linhas de health independentes com CAS.
Um componente nao substitui os dados do outro. Heartbeat mais antigo e revisao
vencida sao recusados. A leitura aplica health_view em cada componente, sem
congelar um estado saudavel antigo que estava embutido no heartbeat do pai.
Datas futuras acima da tolerancia e heartbeats vencidos sinalizam indisponibilidade.
Isso nao cria novo ciclo de consulta ao AD nem envia mensagens.

O painel e montado pelo renderer atual com uma fonte SQL opcional; o caminho
legado permanece o padrao ate selecao futura. O catalogo fechado de onze SELECTs
de estado/detalhes e gerado a partir desse renderer. As consultas de estado
filtram o escopo ativo; detalhes mantem limite 1..100 e offset ate 10.000,
sem consulta a conta fora do escopo. A combinacao de eventos de bloqueio e
query_audit continua igual. Desempate de audit por source_order corresponde
a ordem do indice SQLite original. O sino reutiliza o formatador existente;
os avisos de grupo do V1 continuam preservados.

Resumos mensais usam dois agregados SQL, preservando o fuso fixo Brasilia,
excecoes de acesso, identidades de avisos de senha e ranking. Nao carregam
todos os alertas ou detalhes historicos no Python. Intencoes diretas e de
resumo da mesma conta/ciclo/dia contam uma unica vez, como no leitor original.
Estados e paginas tem limites explicitos; estouro recusa a leitura, sem truncar.
O desempenho do historico real ainda precisa ser medido antes da ativacao.

Escopo, health e dados de leitura compartilham um snapshot SQL REPEATABLE READ.
A publicacao derivada e seu heartbeat sao gravados juntos por CAS; se escopo,
outro publicador ou o proprio componente publication avancarem durante a
montagem, o resultado antigo e recusado. Heartbeats de captura/diretorio podem
avancar sem impedir a publicacao, pois suas linhas nao sao sobrescritas; o
leitor usa o health mais recente no mesmo snapshot da leitura. Leitor recusa
snapshot de outra revisao de escopo. Falha SQL nao
retorna zeros nem abre arquivo local. Recibo de commit perdido exige releitura,
nao repeticao cega. A projecao SQL e dado derivado; eventos/estados normalizados
continuam sendo a fonte, sem promover monitor.json antigo a autoridade.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_alertad_v2_publication.ps1' `
        -TemplateDatabase 'sentinel_alertad_v2_directory_20261229_075113_568'
}
```

Usar senha SQL sentinel_admin. O wrapper confere as 31 tabelas do template
sintetico aprovado e os quatro controles; copia para
`sentinel_alertad_v2_publication_<data_hora>` e aplica 068 somente na nova copia.
O template e preservado. As fixtures adicionais de painel sao apenas sinteticas;
a referencia SQLite e temporaria. O ensaio compara painel, sino, resumos,
expiracao, detalhes paginados e virada do mes em Brasilia. Tambem confere CAS,
rollback, recibo incerto, falha SQL, troca de escopo e, no PostgreSQL nativo,
disputa e snapshot entre conexoes. As 29 tabelas e controles originais devem
permanecer iguais depois da preparacao das fixtures. Nao precisa reiniciar.

Os grants 068 continuam exclusivos do novo isolado e do contrato de worker;
nao criam roles globais nem liberam admissao web a tabelas de coleta/AD.
O pacote ainda nao liga Runtime, DirectoryService e PublicationService reais
a esses adaptadores, nao troca launcher/seletores e nao importa payload real.
Ownership/fencing, permissao/DPAPI da conta real do worker, admissao web com
privilegio minimo, copia de producao e corte continuam pendentes. O ensaio
nativo 068 deve confirmar sintaxe/permissoes/concorrencia antes de prosseguir.

Validacao local: 151 testes do SDK, 41 de modelo/componentes SQL e 15 do feed
de notificacoes passaram (207 no total). Incluem o ensaio integral com double
de transporte, ausencia de arquivos legados, resumos na virada do mes Brasilia,
deduplicacao de expiracao e conflitos de escopo/health. Parser PowerShell,
SomentePlano e git diff --check passaram. O double adapta explicitamente os
agregados PostgreSQL para SQLite; nao e prova de sintaxe ou permissoes nativas.

## Publicacao aprovada; runtime original e dono unico SQL

O retorno do Rigel confirmou 068 em
`sentinel_alertad_v2_publication_20261229_081710_935`: escopo, painel, sino,
resumos, detalhes paginados, heartbeat, CAS, rollback, recibo incerto,
indisponibilidade, disputa e snapshot passaram. As tabelas anteriores foram
preservadas depois das fixtures. Nao repetir 068. Producao permaneceu na selecao
anterior, sem consulta AD ou envio real.

O pacote 069 compoe Runtime, RecoveryController, DirectoryService e
PublicationService originais com os adaptadores SQL ja ensaiados. As opcoes
de armazenamento sao explicitas; o caminho SQLite/arquivos continua sendo o
padrao dos launchers legados. O novo SQLWorker aceita somente prefixo runtime
isolado e exige fonte, clock e sonda de disco fornecidos pelo chamador. Contas
de AD tambem sao explicitas e precisam pertencer ao escopo; sem adaptador AD
explicito ele recusa iniciar essas consultas. Nao ha envio externo ou escolha
automatica de outro banco na falha.

Um advisory lock de sessao, exclusivo do V2 e do banco, impede outro worker.
Sua conexao fica idle depois de confirmar a geracao, sem transacao longa aberta.
A tabela worker_fence registra geracao, PID dono e revisao do escopo. Cada
transacao dos adaptadores valida identidade/porta, geracao, sessao ainda dona e
escopo; escrita mantem FOR SHARE nas linhas de fence/escopo ate commit. A
validacao ocorre tambem antes do commit real. O proximo dono precisa avancar a
geracao por UPDATE e aguarda transacoes antigas terminarem. Conexoes de trabalho
abertas antes da troca de geracao nao podem gravar depois dela. Liberacao antiga
e condicional e nao limpa o novo dono. Estado perdido fica envenenado, sem
reaproveitamento do mesmo objeto.

As validacoes tambem antecedem leituras de fonte/AD. Uma chamada de consulta ja
em voo pode terminar, mas seu processo antigo nao consegue confirmar resultado
ou checkpoint depois de perder o contexto. Nao existe parada/alteracao de AD ou
servicos remotos neste ensaio. Uma transacao em voo mantem a fronteira ate
terminar; a nova geracao nao e admitida antes disso. Escritores pelo adaptador
sem conexao fenced sao recusados no prefixo runtime. Isso e protecao operacional,
nao a separacao final de privilegios entre a identidade web e o worker.

Os componentes do mesmo worker tambem tem exclusao local contra inicializacao
duplicada. Diretorio le no maximo 100 estados de bloqueio por rodada via SQL,
fecha a leitura antes de escrever tarefas/consultar AD e usa a mailbox SQL.
Recuperacao de jobs interrompidos so acontece depois da posse global. Health de
runtime e diretorio usa travas proprias, independentes da publicacao do painel,
para nao parar captura atras de uma montagem de projecao. A retencao SQL 065 e
reutilizada com seu progresso transacional; erro de ownership nao e convertido
em simples aviso de retencao. Os drivers compartilham CaptureBusy no runtime.

O encerramento espera os componentes antes de liberar a sessao. Se um deles
nao encerrar no prazo, o contexto e envenenado e o advisory lock permanece
retido pela conexao ainda aberta ate encerramento controlado do processo;
nao admitir sobreposicao silenciosa. Perda efetiva da sessao ja remove a trava
no servidor e as transacoes antigas ficam protegidas pela geracao.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_alertad_v2_runtime.ps1' `
        -TemplateDatabase 'sentinel_alertad_v2_publication_20261229_081710_935'
}
```

Usar senha SQL sentinel_admin. O wrapper confere o template de 37 tabelas,
cria outra copia e aplica 069 somente em sentinel_alertad_v2_runtime_<data_hora>.
As duas tabelas novas sao worker_fence e o progresso de retencao ja aprovado em
065; o ramo de template escolhido ainda nao tinha esse progresso. Grants ficam
somente na nova copia; nao ha roles globais ou alteracao de tarefas reais.

O ensaio usa threads reais do runtime e dos servicos, mas fonte e leitor AD
sinteticos, clock fixo e disco livre sintetico. Confere captura/efeitos,
mailbox manual, publicacao, parada ordenada, reinicio sem repetir efeitos e
novos eventos apos reinicio. Depois testa outro worker, conexao antiga aberta,
liberacao antiga e perda de sessao com gravacao em voo. No PostgreSQL nativo,
confere que o novo dono fica bloqueado no fence ate rollback da transacao
antiga; testa tambem heartbeat de runtime durante a trava de publicacao.
O template anterior permanece intacto; fixtures mudam somente a nova copia.
Nenhum launcher, worker V1/V2 ou seletor de producao e modificado.

Validacao nativa 069 ainda depende do retorno do Rigel. Os testes locais usam
transporte SQLite explicito/serializado e nao representam concorrencia ou
permissoes PostgreSQL. Admissao web com privilegio minimo, credencial SQL da
conta Windows real do V2, launcher/selecao, copia integral de producao e corte
continuam pendentes. O sucesso deste ensaio nao autoriza carga nem ativacao
automatica e nao encerra a migracao integral do Sentinel.

Validacao local: 151 testes do SDK, 48 de modelo/componentes SQL e 15 do feed
de notificacoes passaram (214 no total). Incluem runtime e threads de servico,
reinicio/continuidade, perda de sessao antes do commit, geracao, mudanca de
escopo e encerramento incompleto sem liberar o dono. Falha terminal de um
componente marca o runtime como fatal se ainda houver contexto SQL valido,
em vez de manter heartbeat saudavel. Parser PowerShell, SomentePlano e
git diff --check passaram. Testes locais usam transporte explicitamente
simulado; a disputa real de geracao e permissoes ainda precisa do retorno nativo.

### Retomada da falha inicial de binding no ensaio 069

O isolado `sentinel_alertad_v2_runtime_20261229_085130_341` foi criado, mas o
ensaio parou em contexto_sintetico_e_escopo_sql. A contagem inicial continha
LIKE 'owned-runtime-%' enquanto execute recebia uma tupla de parametros vazia;
psycopg interpreta esse percentual como placeholder invalido. A correcao usa
LIKE %s com o padrao vinculado como valor. O transporte de testes agora aplica
esse contrato inclusive com tupla vazia, reproduzindo a falha anterior e
conferindo o harness completo com o binding corrigido. Nenhum contrato de
persistencia, regra, schema ou seletor de producao muda nessa correcao.

Nao recriar esse banco nem reaplicar 069. A opcao ResumeDatabase e exclusiva
de falha antes da primeira admissao de worker: executa check-prestart em
REPEATABLE READ/READ ONLY, exige fence versao 1/geracao 0/sem dono, progresso
de retencao vazio, ausencia de eventos/efeitos/detalhes owned-runtime-* e do
pedido manual fixo do ensaio. Confere tambem o escopo normalizado e as
autoridades anteriores. Qualquer geracao iniciada, mesmo ja encerrada, recusa
a retomada; nunca zera contadores ou limpa fixtures para forcar passagem.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_alertad_v2_runtime.ps1' `
        -ResumeDatabase 'sentinel_alertad_v2_runtime_20261229_085130_341'
}
```

A retomada usa a credencial SQL DPAPI existente, sem createdb, DDL ou nova
copia. So inicia o ensaio depois do JSON de conferencia inicial confirmada.
Se recusar, preservar o banco e enviar o retorno; nao usar TemplateDatabase
como tentativa automatica de contornar. Erros novos incluem somente tipo
de excecao de lista fechada, etapa/codigo/SQLSTATE; sem mensagem bruta ou dados.

## Runtime aprovado; contrato web de privilegio minimo

O Rigel confirmou a retomada de geracao zero e aprovou 069 no proprio
`sentinel_alertad_v2_runtime_20261229_085130_341`. Runtime/servicos SQL,
mailbox, parada, reinicio sem duplicacao, continuidade, recusa de segundo dono,
conexao antiga, liberacao antiga, rollback na perda de sessao e takeover atras
da transacao antiga passaram. Os heartbeats independentes tambem passaram.
Nao repetir 069. Producao, V1/V2 ativos e fontes reais foram preservados.

O pacote 070 cria quatro funcoes RPC acessiveis a sentinel_api: snapshot do
painel, detalhes paginados de conta ativa, status de pedido e admissao manual.
Um helper interno de status nao e executavel pela API. Todas as funcoes usam
SECURITY DEFINER sob sentinel_owner, search_path fixo pg_catalog, relacoes
qualificadas e parametros tipados. Nao recebem SQL, targets, datas, status,
contadores ou digests arbitrarios para gravacao. API nao recebe grants de
tabela, coluna ou criacao de objetos. Schema/data de producao nao sao alterados.

A admissao manual deriva o escopo completo no servidor, exige painel e
heartbeats recentes e dono SQL vigente, preserva limite de 500 contas,
capacidade de 128 pendencias, TTL de 15 minutos, reuso e idempotencia. A ordem
de travas e escopo antes de comandos, como no worker. Targets SID ASCII sao
ordenados e serializados com a mesma forma compacta do SDK; o digest funcional
e comparado com hashlib da referencia. A API so pode criar pending via funcao;
nao pode confirmar trabalho, publicar health ou mexer na coleta/AD/fence.
Clock e timestamps de admissao/status vem do servidor, nao de argumento web.

O cliente WebGateway aceita apenas o novo prefixo web, sentinel_api e porta
5433; usa quatro statements fixos e verifica autorizacao antes de consultar
SQL. Reutiliza formadores do painel/sino, expira heartbeat por componente e
recusa conta fora do escopo. Detalhes sao limitados no cliente e no servidor.
Recibo de commit perdido nao gera retry automatico: o identificador fica
disponivel para reconciliacao por status. Nao consulta arquivos ou collector
como fallback. A identidade collector e recusada pelo cliente API.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_alertad_v2_web_gateway.ps1' `
        -TemplateDatabase 'sentinel_alertad_v2_runtime_20261229_085130_341'
}
```

Usar senha SQL sentinel_admin nos prompts, inclusive no Python para prova da
role. O preflight exige runtime sintetico parado e role API sem poderes amplos;
nao altera membership para forcar passagem. Cria outra copia web e instala 070
somente nela. A prova autentica como admin e aplica SET LOCAL ROLE sentinel_api
antes dos dados, depois de SET TRANSACTION. Isso exercita os privilegios reais
da role e nao comprova login/cofre exclusivo de API; essa pendencia permanece.
Nao cria login nem modifica roles globais ou seletores.

Na nova copia, somente o health sintetico e alinhado ao clock SQL; registros
de evento, observacao e historico do template nao tem datas reescritas. Um ator
de worker simulado com dono SQL atende os pedidos manuais pelo SDK original,
sem fonte Windows/AD real. O ensaio verifica ACLs de tabela/coluna, tentativas
reais de acesso recusadas, helper privado, igualdade de pedido/digest com
mailbox SQLite temporaria, reuso, consumo e recibo incerto. Depois compara
painel, sino e paginas com o leitor SQL aprovado e recusa pedido com coletor
parado. O template anterior fica intacto. Nenhum envio externo e executado.

Validacao local: 151 testes SDK e 75 SQL/modelo/notificacoes passaram (226),
incluindo dez do cliente gateway; parser PowerShell, SomentePlano e diff --check
aprovados. O PL/pgSQL, ACLs e chamadas RPC reais ainda dependem do Rigel. Nao
substituir essa prova por mocks nem declarar ativacao concluida. Login/cofre
real da API, credencial da conta do worker, launcher/selecao, carga integral e
corte continuam pendentes. Os dois repositorios devem receber a mesma main
apos a integracao deste pacote.

## Falha na primeira etapa 070 e retomada do isolado existente

O banco `sentinel_alertad_v2_web_20261230_102520_380` foi criado e recebeu
070; o Python parou em `permissoes_efetivas_api` com OperationalError sem
SQLSTATE, antes de health, dono ou pedidos sinteticos. Isso nao confirma
falta de privilegios: a conexao admin pode ter falhado antes da consulta.
Nao recriar nem apagar o isolado e nao alterar grants por esse retorno.

`-SenhaPopup` permite colar a senha SQL sentinel_admin na etapa Python;
senha vazia e recusada. Categorias fechadas de erro ajudam a distinguir
autenticacao, recuperacao do servidor, timeout e limite de conexoes; nenhuma
mensagem bruta de libpq ou senha e exportada.

Primeiro, conferir somente por leitura:

```powershell
& '.\scripts\database\rehearse_alertad_v2_web_gateway.ps1' `
    -TemplateDatabase 'sentinel_alertad_v2_runtime_20261229_085130_341' `
    -ResumeDatabase 'sentinel_alertad_v2_web_20261230_102520_380' `
    -SomenteConferir -SenhaPopup
```

A comparacao usa snapshots read-only separados: identidade/porta/diretorio,
39 tabelas com ate 5000 linhas cada e ate 64 MiB de relacoes, worker sem dono,
nenhum pedido pendente/em execucao, cinco funcoes presentes no alvo, colunas
e fingerprints integrais das linhas contra o template aprovado. A comparacao
entre bancos nao e atomica; nao iniciar outros ensaios nesses isolados durante
a conferencia/retomada. Nao acessa credencial collector nem grava dados.

Depois de confirmada, retirar apenas `-SomenteConferir` para retomar o ensaio.
A retomada repete a conferencia antes dos testes, nao executa createdb/DDL,
nao restaura valores, nao zera geracao e nao contorna divergencias. Se um
teste posterior gravou dados sinteticos, a comparacao deve recusar retomada;
preservar esse estado para diagnostico. Producao e template sao preservados.
