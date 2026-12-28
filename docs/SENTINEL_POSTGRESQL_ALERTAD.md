# AlertAD V1 e V2: levantamento para PostgreSQL

O responsavel confirmou em 23/12/2026 que as duas versoes precisam continuar
funcionando. A integracao web atual da main prefere a projecao V2 quando seu
opt-in esta habilitado; isso nao encerra o worker V1. Migrar persistencia nao
autoriza substituir um worker pelo outro, reiniciar cursores ou reenviar alertas.

## Primeira conferencia no Rigel

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\audit_alertad_source.ps1' -Leve
}
```

O wrapper consulta tarefas candidatas sem exportar nomes, contas ou comandos.
Nao executa, pausa, habilita ou modifica tarefas. Uma tarefa em Running nao
comprova saude, entrega ou instancia efetivamente ligada a tela.

O auditor Python le `environment.json`, somente para as secoes `alertad` e
`alertad_v2`, e considera overrides do ambiente do console. Isso nao comprova
o ambiente efetivo da web ou de wrappers de tarefas. Nao importa config.py,
Flask, workers nem classes de armazenamento. O JSON completo nao e exportado.

Sao examinados os caminhos declarados no console e candidatos documentados:
V1 em `C:\ProgramData\Sentinel\AlertAD\data\alertad.db`; V2 em
`C:\AlertAD-Test\v2-integrated` e `C:\AlertAD-Test\v2-state`. Esses candidatos
V2 incluem homologacao: sua presenca nao os transforma em producao. Nenhuma
busca recursiva de bancos ou leitura de scripts de tarefas e executada.
Se o deployment usa outro caminho, ele precisa ser identificado antes do corte;
os argumentos `--v1-database` e `--v2-state-dir` permitem auditar um caminho
local absoluto conhecido, sem publica-lo no retorno.

## Escopo da leitura

V1: schema 7, eventos, entregas, checkpoints, aliases, ocorrencias e estados de
contas/autenticacao/bloqueio. Retorna apenas contagens e modo production/dry_run.
V2: capture.db (schema 3), effects.db e directory.db (schemas 1/2), mais
web_commands/commands.db (schema 1). Inclui tabelas exclusivas do perfil integrado.
Nao transforma notices/outbox em entregas realizadas nem valida regras de AD.

Com -Leve, cada tabela/estado e contado ate mil registros; quando existem mais,
o nome fixo da tabela/estado aparece na lista acima_limite_contagem. O numero
mil nessas listas e um limite inferior, nunca um total exato. Valores de estados
desconhecidos nao sao exportados. Os estados V2 done/partial sao reconhecidos;
done de um job nao significa entrega de mensagem.

Para capture, sao lidos os dois contadores de fila mantidos pelo produtor; o
auditor nao reconta work_items por done. Eles sao declaracoes do banco, nao
uma prova independente de consistencia com os trabalhos. Nem o modo completo
faz esse scan; a validacao integral fica para copia isolada consistente.

Cada banco e aberto com mode=ro, query_only e trusted_schema desabilitado.
O authorizer permite apenas contagens, estados fixos e o modo V1; bloqueia
payloads, comandos de escrita e ATTACH. Identidades/application_id e versoes
sao conferidas antes da inspecao. O inventario de tabelas nao substitui uma
validacao integral das colunas, vinculos, cursores ou conteudos para migracao.

A leitura tem orcamento de dois segundos por banco e 250 ms para lock; recusa
fontes acima de 16 GiB, schemas acima de 256 tabelas, caminhos remotos,
redirecionados ou com hard links, inclusive sidecars. Falhas sao sanitizadas.
Uma fonte ausente nao e criada. WAL comprometido e visivel; nao usar immutable.
SQLite pode utilizar bookkeeping WAL/SHM, mesmo sem gravacoes logicas.
Cada banco tem sua transacao de leitura; nao ha snapshot atomico entre bancos.
Limites podem exigir uma estrategia posterior para uma fonte maior ou ocupada.
O codigo de falha agora distingue timeout, bloqueio e recusa do authorizer e
informa a etapa fixa; nao devolve mensagens SQLite ou valores sensiveis.

O resultado nao informa contas, SIDs, XML, payloads, bookmarks, tokens, destinos,
nomes de tarefas, caminhos ou segredos. Nao acessa PostgreSQL, DPAPI ou AD;
nao envia mensagens, reinicia processos ou altera selecao de backend.

## Continuacao apos o levantamento

Confirmar os caminhos/configuracoes efetivos de cada worker e da web, incluindo
perfis HML separados. Em seguida, definir o modelo SQL e ensaiar copia isolada
com comparacao integral. Preservar deduplicacao, posicoes de captura, streams,
fila, claims, tentativas, resultados incertos e intencoes de entrega de cada
versao. Ativacao exige fronteira segura entre escritores e consumidores;
o levantamento nao autoriza corte ou limpeza das fontes.

## Retorno inicial do Rigel em 23/12/2026

Tarefas V1 e V2 estavam habilitadas/executando. A configuracao do console
habilitava ambas; V1 schema 7 foi lido em production, com 42 eventos,
210 entregas sent, 42 aliases e um checkpoint. O V2 configurado tinha
8.032.388 capture_events/work_items e 7.933.773 event_details; capture/effects
terminaram sem confirmacao da leitura. O erro anterior era generico e nao
permite atribuir a falha a timeout ou permissao sem nova conferencia leve.
directory e commands foram lidos; seus estados anteriormente agrupados como
outros precisam da classificacao corrigida. Outro candidato V2 schema 1 tambem
foi encontrado, sem provar que esteja ativo. Nao somar, fundir ou eliminar essas
fontes. As contagens sao de snapshots separados; sua diferenca nao mede backlog.

## Leitura leve confirmada e primeiro ensaio V1

O retorno de 23/12 as 18:47 UTC confirmou a leitura dos oito bancos presentes.
No V2 configurado, os contadores declararam recent=0 e recovery=26.825;
nao foram recontados nem equivalem a entregas externas pendentes. O outbox de
effects e interno. Nao disparar seus registros como mensagens Teams/email.
O V1 continuou com 42 eventos/aliases, 210 entregas sent e um checkpoint.

A primeira carga isolada e exclusivamente do V1. Nao voltar a repetir o
levantamento completo dos bancos maiores para iniciar esta etapa:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_alertad_v1.ps1'
}
```

Execute como a conta Windows da web. O script primeiro cria uma pasta restrita
em E:\Sentinel\PostgreSQL\backups, le somente a fonte V1 declarada no console e
grava alertad-v1.json. As 12 tabelas, seus 102 campos, ordem original e contador
de operational_occurrences pertencem a uma unica transacao SQLite somente
leitura. A copia integral e relida/comparada antes de pedir ENSAIAR. Nao exponha
o JSON integral: ele contem contas, textos, bookmarks e tokens operacionais.

A leitura exige schema 7 exatamente compativel, recusa tabelas/colunas extras,
tipos nao representaveis, NUL, chaves nulas/duplicadas e referencias orfas; nao
normaliza valores para fazer a carga passar. Limites: 100 mil linhas no total,
4 MiB por campo textual, 64 MiB serializados, dois segundos de leitura e 250 ms
de lock. Falha preserva a fonte; nao iniciar worker para gerar um snapshot.

Depois de ENSAIAR, use a senha SQL de sentinel_admin nos prompts PostgreSQL.
O contexto e validado em 127.0.0.1:5433 e E:\Sentinel\PostgreSQL\data. O script
cria um banco novo a partir de template0, restringe CONNECT e aplica 058 somente
nele. O SQL recusa sentinel, Aegis e nomes fora do padrao de ensaio. Nao altera
roles globais nem restaura dump de producao sobre um banco existente.

O modelo possui 12 tabelas normalizadas e uma linha de controle. Os campos
temporais permanecem textos originais, sem conversao/inferencia de fuso; textos
usam collation C e o banco e UTF8. source_order preserva a ordem/rowid original;
o maior identificador de ocorrencias continua preservado mesmo se a linha que
o utilizou tiver sido removida no SQLite. Mensagens/JSON textuais nao viram jsonb.

sentinel_collector utiliza sua credencial SQL DPAPI existente para inserir e
reler os valores integrais, inclusive via RETURNING, na mesma transacao. A carga
e revertida explicitamente, as 13 tabelas sao conferidas vazias apos rollback e
o isolado/copia restrita sao mantidos. Nao ha commit de dados, selecao de backend,
pausa/reinicio de tarefas, consulta AD ou envio de alertas. Falha exige conferir
a etapa, sem repetir automaticamente ou eliminar os artefatos.

Este teste prova transporte e comparacao do modelo. Nao prova o runtime SQL:
coletores, claims/retentativas, concorrencia, cursores, notificacoes e telas V1
ainda precisam de adaptacao e ensaios. Permissoes atuais do modelo isolado sao
SELECT/INSERT, sem UPDATE/DELETE para collector. Ativacao em producao nao esta
disponivel nesta etapa. V2 e seu estado de recuperacao ficam preservados.

## Modelo 058 confirmado no Rigel e nucleo SQL isolado

O retorno nativo confirmou transporte integral das 12 tabelas/102 campos,
42 eventos, 42 aliases, 210 entregas sent e um checkpoint. RETURNING e SELECT
conferiram, os dados foram revertidos e as 13 tabelas do isolado ficaram vazias.
Origem mantida: sentinel_alertad_v1_rehearsal_20261223_160729_897; copia restrita
em alertad-v1-rehearsal-20261223_160729_897. Nao repetir a captura/carga 058.

O proximo teste usa uma copia **nova** desse isolado vazio, nao os dados reais:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_alertad_v1_core.ps1' `
        -SourceDatabase 'sentinel_alertad_v1_rehearsal_20261223_160729_897'
}
```

Use a conta Windows da web e a senha SQL sentinel_admin nos prompts. O wrapper
confere a instancia/isolado original em transacao somente leitura e exige todas
as tabelas 058 vazias. Cria sentinel_alertad_v1_core_<data_hora>, restringe seu
acesso e aplica 059 somente nessa copia. Nao altera o isolado 058 nem producao,
nao acessa o SQLite original e nao habilita/para tarefas. Falha preserva ambos
os isolados, sem retry automatico ou exclusao de artefatos.

IsolatedV1Core reutiliza as regras/DTOs atuais de EventStore para um conjunto
explicito de operacoes: admissao/idempotencia, aliases, snapshot, checkpoint CAS,
fila pendente/bloqueada, claim, conclusao por token, abandono/recuperacao incerta,
seis tentativas, ocorrencias e resolucao. Nenhum EventStore SQLite e instanciado.
As consultas sao mapeadas para 24 templates PostgreSQL fechados e parametrizados;
qualquer SQL novo ou fora do contrato e recusado. Os testes verificam que o
registro continua correspondendo ao codigo de regras reutilizado.

Cada chamada usa transacao propria. Escritas travam a linha de controle com
FOR UPDATE, preservando o escritor serial do V1; leituras usam snapshot
REPEATABLE READ/READ ONLY. O lock nao envolve rede: claim confirma antes de
qualquer entrega, e este ensaio nao possui notificador. Counters transacionais
atribuem source_order e occurrence_id sem reinicializar identificadores. Falha
de confirmacao de commit e reportada como incerta e nao e repetida.

O ensaio nativo usa eventos XML sinteticos versionados e duas conexoes para
disputar admissao, checkpoint e claim. Confere rollback de evento+checkpoint,
token incorreto, sent nao reenfileirado, seis falhas/ocorrencia atomica, prazo
incerto preservado apos recuperacao sem executor ativo e contador sintetico
alto com lacuna de conflito. Nao consulta AD/Event Log, chama Teams/email nem
mata um processo real. Os dados sinteticos ficam confirmados somente na nova
copia para conferencia. A credencial SQL collector existente e utilizada.

Esse nucleo **nao e o runtime V1 completo**. Faltam autenticacoes, rotinas de
bloqueio, demais diagnosticos/leitores, integracao do worker e da web, prova do
lock exclusivo do processo e ativacao. Nao ha factory padrao, seletor SQL,
fallback ou caminho de producao: o construtor exige nome de isolado core e uma
factory de conexao explicita. O modelo 059 e o nucleo recusam o banco sentinel.

## Nucleo 059 confirmado e ensaio de contas/leitores

O retorno nativo confirmou disputa entre conexoes, checkpoint/evento atomicos,
claim/token, seis tentativas, ocorrencia terminal, prazo incerto e contador sem
reutilizacao. Dados sinteticos mantidos em
sentinel_alertad_v1_core_20261223_162609_723. Nao repetir nem limpar esse ensaio.

O proximo comando copia esse core para **outro** banco, aplica 060 somente na
copia e verifica autenticacoes, bloqueios, validade e projecoes:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_alertad_v1_accounts.ps1' `
        -SourceDatabase 'sentinel_alertad_v1_core_20261223_162609_723'
}
```

O script exige a conta Windows da web e usa senha SQL sentinel_admin para criar
a copia sentinel_alertad_v1_accounts_<data_hora>. A origem e conferida somente
por leitura, deve conter o controle 059 e ainda nao conter autenticacoes ou
escopo de contas. A origem e producao nao sao modificadas. O collector usa sua
credencial existente para os cenarios SQL; falha preserva todos os isolados.

O registro fechado passa a incluir as consultas dos metodos de autenticacao,
bloqueios, diagnosticos, leitores Sentinel, e helpers de validade/manual_refresh.
INSERT OR IGNORE e representado por ON CONFLICT DO NOTHING: incompatibilidades
de tipo/NOT NULL/CHECK falham, sem descartar dados ou confirmar checkpoint.
INSERTs posicionais nomeiam explicitamente as colunas, incluindo source_order.
O builder manual reproduz o registro e os testes verificam correspondencia com
as fontes; ele nao e executado em runtime nem importa o aplicativo.

O adaptador conserva os DTOs e regras atuais. Tipos nulos em filtros recebem
cast explicito; somas de bigint voltam como inteiros; a ordenacao NOCASE usa
translate ASCII e collation C para manter a regra SQLite, sem alterar nomes.
source_order permanece interno, inclusive em SELECT *. Literais percentuais
de LIKE sao escapados para o binding psycopg, sem alterar valores fornecidos.
Aliases de projecao nao sao reescritos como nomes de tabelas.

O leitor abre transacao REPEATABLE READ/READ ONLY e nao faz fallback SQLite.
O ensaio confere pagina de autenticacoes/historico, contas e excecoes, alertas,
validade, resumo mensal e status. Tambem confere snapshot estavel enquanto outra
conexao muda o escopo; uma nova leitura enxerga a mudanca apos o fechamento.

Dados sao sinteticos, incluindo SID, nomes, eventos e respostas de diretorio.
Os mesmos cenarios de regras rodam localmente no V1 original e no transporte
SQL de teste. O nativo deve provar que protocolos nao somam falhas indevidamente,
replay/evento atrasado nao repetem alerta, bloqueio atrasado reconcilia historico,
Fortinet continua isento somente dos alertas de acesso, CAS protege revisao de
bloqueio e tres respostas inconclusivas nao viram desbloqueio. Uma confirmacao
simulada posterior pode desbloquear; nao ha consulta ao AD real.

Validade usa PasswordExpiryMonitor com leitor falso, consulta diaria/deduplicacao
e reset simulado. O pedido manual e inserido como fixture sintetica: isso testa
claim/conclusao do worker, nao o endpoint web de criacao do pedido. Nenhum cliente
Teams/email e criado. Linhas anteriores da copia sao comparadas integralmente;
os novos dados sinteticos ficam mantidos so nela.

Continuam pendentes os adaptadores do processo/worker e seus locks, endpoints
web (inclusive criacao de refresh), selecao de backend, carga final, backup e
aceite real. V1/V2 de producao continuam nas fontes atuais nesta etapa.

## Contas/leitores 060 confirmados e ensaio de worker/web

O Rigel confirmou todos os cenarios de contas/leitores, inclusive snapshot
estavel durante escrita e dados anteriores preservados. Resultado mantido em
sentinel_alertad_v1_accounts_20261228_070318_811. Nao repetir nem limpar 060.

O ensaio seguinte precisa de um banco novo vazio para os fixtures do worker.
Usa o **modelo 058 vazio preservado como template**, sem reler SQLite nem repetir
o transporte de dados reais. 059/060 aceitam tambem o prefixo runtime apenas para
este fim, sempre na instancia de ensaio; continuam recusando sentinel e Aegis.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_alertad_v1_runtime.ps1' `
        -SourceDatabase 'sentinel_alertad_v1_rehearsal_20261223_160729_897'
}
```

Execute como a conta Windows da web. Use a senha SQL de sentinel_admin nos
prompts PostgreSQL. O wrapper confere todas as tabelas 058 vazias por leitura,
cria sentinel_alertad_v1_runtime_<data_hora> restrito, aplica 059/060/061 so nele
e mantem todos os isolados anteriores. Falha preserva a copia nova; nao repetir
automaticamente. A leitura de tarefas retorna apenas indicios de conta/versao
e mencao ao repositorio; nao comprova o interpretador/modulo carregado.

### Exclusao e geracao do worker

worker_instance_lock conserva o lock de arquivo para EventStore SQLite e aceita
um contexto explicito do store SQL. O CLI recebe factory opcional, sem seletor
ou dependencia nova do Sentinel no pacote standalone. Defaults continuam SQLite.
--initialize-at-end agora executa dentro do lock, antes da coleta, e continua
recusando checkpoint existente. A thread de entrega e aguardada antes de liberar
o contexto, inclusive durante shutdown.

O SQL usa uma conexao **nova e dedicada** por contexto para um advisory lock
de sessao (namespace V1, recurso fixo, escopo do banco). Nao usar pool/reutilizar
essa conexao: o PostgreSQL permite aquisicao reentrante na mesma sessao.
O lock de sessao sobrevive a commit/rollback e termina com a sessao, conforme
[PostgreSQL 18](https://www.postgresql.org/docs/18/explicit-locking.html#ADVISORY-LOCKS).

061 adiciona uma linha de controle com geracao monotona e PID proprietario.
Cada operacao do worker SQL exige contexto ativo, geracao/PID correspondentes
e lock concedido em pg_locks. Escritas seguram a linha de geracao FOR SHARE ate
terminar; leituras validam propriedade sem lock de escrita. As mesmas verificacoes
ocorrem ao final da transacao e imediatamente antes do notificador. Perda de
propriedade invalida o store; nao reconecta ou faz fallback. Uma liberacao antiga
nao pode apagar o dono de uma geracao posterior.

Um envio externo ja iniciado ainda pode ter resultado incerto. Isso nao prova
entrega exatamente uma vez: continuam preservados claim, token, prazo incerto e
reconciliacao do protocolo V1. Nenhum lock de transacao e mantido durante rede.
O lock de sessao continua aberto ate a thread de entrega terminar.

### Fronteiras de integracao ensaiadas

O nativo usa o CLI --once e o AlertWorker continuo com Event Log, diretorio e
notificadores falsos. Outro processo Python tenta adquirir o mesmo estado durante
o envio simulado e apos o encerramento. O teste fecha a sessao proprietaria e
tambem simula perda do lock com conexao antiga ainda aberta: o store antigo nao
pode continuar gravando nem remover a nova geracao. Os filhos recebem apenas
o nome do isolado; leem sua credencial SQL DPAPI existente, sem senha em argv.

Os consumidores monitor_data e load_alertad_notifications recebem o leitor SQL
explicito. A atualizacao manual recebe backend explicito e reutiliza as mesmas
funcoes de pedido/status do V1. Nao operador e recusado antes de consultar dados.
Dois pedidos concorrentes compartilham o id; o worker confirma o pedido sem novo
envio. A precedencia V2 e o feed V1 de grupos sao conferidos com V2 falso, sem
abrir bancos V2 de producao. Ambiente do console nao escolhe fontes no fixture.

Os callbacks sao internos; nao ha parametro HTTP nem flag de producao para
habilita-los. Nao se trata de um teste HTTP/login do servidor real. A selecao
persistida, bootstrap efetivo, tarefas, credenciais da identidade do worker,
carga final/backup e aceite de producao continuam pendentes. Git pull nao atualiza
automaticamente uma instalacao standalone externa do AlertAD. Nenhum script
desta etapa altera tarefas, cofre de ferramentas ou o backend de producao.

## Worker/web 061 confirmados; conferir deployment antes da troca

O Rigel confirmou o ensaio completo em
sentinel_alertad_v1_runtime_20261228_082201_937: CLI, worker continuo/shutdown,
disputa com outro processo, perda de sessao e geracao antiga, monitor, sino,
feed com V2 falso e refresh concorrente sem novo envio. Nao repetir este ensaio.
Esse resultado nao selecionou PostgreSQL em producao.

Antes de montar a acao final da tarefa, executar somente a conferencia abaixo:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\audit_alertad_v1_deployment.ps1'
}
```

Usar a conta Windows da web. Nao pede senha, nao cria banco nem carrega novamente
os dados. A credencial SQL existente e usada somente para confirmar por SELECT
a identidade sentinel_collector no banco sentinel/5433, sob a conta do console.
Isso nao comprova acesso SQL sob outra identidade do worker.

O script le tarefas candidatas V1 e comandos de processos Python locais; exclui
candidatos V2 e nao executa os comandos encontrados. O inventario bruto passa
apenas por memoria/stdin e nao e salvo ou exportado. O retorno possui apenas
indicadores: conta da tarefa comparada com console, estado, launcher/wrapper
reconhecido, database literal comparado ao configurado na web, seis modulos
comparados com a copia do repositorio (ignorando apenas CRLF), presenca de
arquivos declarados, JSON de settings estruturalmente objeto e dependencias do
Python alvo. Conteudo de arquivos Graph/ambiente do worker nao e lido; somente
metadados de existencia. Configuracao web e settings nao sao exportados.

Nomes/caminhos/argumentos, hashes, contas, segredos, eventos e bookmarks nao sao
exportados. Arquivos de codigo/settings tem limite de 1 MiB; leituras de conteudo
recusam UNC, expansoes de variaveis e componentes reparse. Wrappers personalizados,
caminhos relativos e comandos dinamicos ficam nao identificados; nao se infere
que usariam os defaults. Nao se associa tarefa a processo somente pelo nome.
O ambiente efetivo de um processo ja iniciado, contexto Graph e sua identidade
ainda precisam ser preservados na preparacao da troca. JSON objeto nao equivale
a validacao funcional completa das configuracoes.

Esta conferencia fornece os dados de deployment para preparar selecao/carga final,
backup, mudanca controlada do worker e aceitacao de producao. Nao ha reinicio,
alteracao de tarefas, mudanca de backend ou fallback automatico nesta etapa.

## Deployment confirmado e selecao final preparada

O retorno do Rigel identificou uma tarefa V1 habilitada/executando, conta igual
a web e launcher/wrapper embutidos no repositorio. Seus seis modulos conferem;
database e settings literais estao presentes, e o database confere com a web.
Dois processos Python apresentaram os mesmos parametros; isso isoladamente nao
comprova dois workers (o redirector de virtualenv pode ter processo filho).
Os candidatos desabilitados/divergentes nao sao a tarefa a ser migrada.
Sob a conta do console, SQL foi confirmado. No alvo .venv31410, pywin32 312 e
python-dotenv 1.1.1 foram instalados; win32evtlog, dotenv e psycopg importaram.

A selecao explicita agora esta implementada, **sem marcadores em producao**:
instance/alertad-v1-storage.json contem backend e origin; o marcador complementar
instance/alertad-v1-sql-only.json contem version=1. Somente ambos ausentes mantem
o caminho legado. Qualquer selecao parcial, invalida, com duplicatas, outra origem,
maquina/modo divergente ou SQL indisponivel falha sem fallback local.
Cada conexao SQL valida o recibo de origem em operacional.alertad_v1_cutover.
As conexoes sao fixas para sentinel_collector, localhost/5433, banco sentinel e
credencial DPAPI da identidade atual; nenhum endereco vem dos marcadores.

Worker/CLI usam scripts/run_alertad_v1_sql.py com as regras originais do pacote
via factories explicitas. O wrapper ganha -SentinelSql: conserva os argumentos
operacionais e usa .venv31410 somente quando essa opcao for explicitamente passada
na tarefa. O launcher embutido tambem recusa abrir SQLite quando qualquer marcador
SQL existe. O CLI SQL permite worker, consultas, relatorio e ocorrencias; recusa
init-db, parse, dry-run e initialize-at-end. Resolver ocorrencia exige exclusao
contra o worker. Exportacao protege origem/aliases, marcadores e environment.json.
Painel/sino/refresh escolhem o mesmo backend, com autorizacao e precedencia V2
preservadas. A selecao nao habilita uma area ou rotina antes desabilitada.

062 compoe, em uma transacao, os mesmos objetos/regras de 058-061 e acrescenta o
recibo de origem. E gerado por tools/manual/build_alertad_v1_cutover_sql.py.
Permite somente sentinel ou um isolado selection novo no data_directory Sentinel.
Nao aplicar manualmente em producao. O transporte final preserva as doze tabelas,
ordem original, highwater, textos, datas, checkpoints e estado de entregas. Confere
RETURNING/SELECT completos e contador next_source_order acima da maior ordem em
qualquer tabela. Exige destino vazio e exclusao transacional contra o worker;
nao tenta novamente um commit sem confirmacao. O chamador controla a transacao.

Conferir o caminho final **somente no novo isolado**, com dados sinteticos:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_alertad_v1_selection.ps1'
}
```

Senha SQL sentinel_admin nos prompts. O wrapper verifica a instancia e cria
template0 novo; aplica 062 somente nele. A selecao usa arquivos temporarios no
processo do ensaio, sem alterar instance/ de producao. O teste confirma carga,
proveniencia, contador, checkpoint anterior, CLI --once duas vezes sem repetir
envio, leitores web padrao com selecao automatica e indisponibilidade sem SQLite.
Event Log, diretorio e notificadores sao simulados; V2 usa fixture sem banco real.
Nenhum job, entrega, pausa, tarefa ou marcador de producao e modificado.

Continuam pendentes a confirmacao nativa deste caminho final e a ativacao real:
backup, pausa da tarefa V1/web, copia fresca e comparacao integral, carga unica,
selecao persistida, ajuste controlado da tarefa, retomada e aceite. O ensaio nao
declara a migracao de producao concluida.

## Selecao final confirmada no Rigel; ativacao do V1

O Rigel confirmou 062/carga/selecao em
sentinel_alertad_v1_selection_20261228_092943_661: checkpoint preservado, contador
apos a maior ordem original, CLI reiniciado sem reenviar sent, painel/sino com
selecao automatica e indisponibilidade sem SQLite. Preservar o isolado aprovado.

O wrapper agora detecta qualquer marcador SQL na instalacao C:\Automacao e escolhe
automaticamente .venv31410 e scripts/run_alertad_v1_sql.py. A tarefa existente
conserva acao/argumentos, working directory, identidade, logon, elevacao e gatilhos;
nao e registrada novamente nem recebe usuario/senha Windows. Uma selecao parcial
continua falhando fechada. Sem marcadores, o comportamento anterior e preservado.

Executar no PowerShell **elevado**, na conta Windows da web/V1:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\activate_alertad_v1.ps1' `
        -ReviewedDatabase 'sentinel_alertad_v1_selection_20261228_092943_661'
}
```

O preflight identifica uma unica tarefa habilitada com o wrapper embutido e conta
igual a web/console. Recusa wrappers/parametros dinamicos, comandos embutidos,
dry-run, once, reset e argumentos desconhecidos/duplicados. Compara database ao
configurado na web e valida settings/dependencias. Confere o isolado aprovado por
leitura e exige ausencia de todos os quinze objetos de destino em producao.
Exporta XMLs e plano da tarefa para pasta nova com ACL privada, sem exibir contas,
argumentos, caminhos operacionais ou credenciais. Mostra contagens atuais antes
do prompt ATIVAR SQL; outros escritores da origem precisam estar pausados.

Apos confirmar: cria/valida backup SQL atual; desabilita/para somente V1 e web;
espera parada; verifica ausencia do listener 5000 e acao/identidade originais.
Adquire o lock de arquivo legado, sem criar EventStore/migrar SQLite, e congela
as doze tabelas/contador em frozen.json privado. Um processo orfao que conserve
o lock impede a carga; nenhum processo e encerrado por um filtro generico.
O arquivo SQLite, seus estados/claims/prazos incertos e todos os isolados sao
preservados. Nao se prometem entregas exatamente uma vez quando um envio externo
ja iniciado tem resultado incerto; conserva-se o protocolo de reconciliacao V1.

062 e aplicado em uma transacao. A carga exige destino vazio e tenta commit
uma unica vez, com pausa/origem conferidas antes e depois dos INSERTs. Falha
antes do commit reverte todas as tabelas. Perda de confirmacao de commit (inclusive
falha posterior de limpeza) nunca provoca nova carga automatica. A selecao so
ocorre apos comparar integralmente SQL/copia/origem ainda pausada. Instala os
marcadores complementares sem sobrescrever valores divergentes e valida a origem
do recibo SQL. Os backups e XMLs permanecem na pasta alertad-v1-cutover emitida.

Na retomada, o worker SQL publica em runtime_metadata somente instante, geracao
do lock e resultado da leitura local do Event Log. O SDK SQLite nao recebe esse
comportamento: o callback existe apenas no store selecionado. O teste de saude
exige lock real em pg_locks, geracao correspondente, leitura bem-sucedida ha no
maximo 120 segundos, leitor web SQL e HTTP 200. Uma tarefa Running, um heartbeat
de geracao anterior ou uma leitura falhada nao confirmam saude. A checagem nao
envia notificacao de teste nem consulta bancos V2; o worker retomado continua as
coletas/entregas habituais sob as mesmas configuracoes.

Falha preserva a etapa e pasta e nao restaura SQLite automaticamente. -Retomar
-BackupDirectory <pasta emitida> e reservado para conferencia orientada: nunca
aplica DDL nem chama apply. Antes da primeira partida compara integralmente a
carga ja existente e pode completar marcadores identicos; depois da partida
valida recibo/selecao atuais e retoma SQL sem substituir dados que avancaram.
Se o commit nao ocorreu, a retomada falha em vez de importar silenciosamente.
Nao remover marcadores nem repetir o comando inicial apos erro.

Ainda conferir no navegador o painel/sino e acompanhar as entregas reais normais
antes de declarar aceite do V1. V2 continua na persistencia anterior; sua migracao
nao e concluida por esta ativacao. Excel/DPAPI continuam nas excecoes autorizadas.
