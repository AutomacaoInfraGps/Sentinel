# Revisao de Acessos: preparacao da persistencia SQL

## Situacao

Proxima fronteira depois da ativacao de firmware 051. Nenhuma alteracao de backend,
schema SQL, fila, executor PAD ou agendamento e feita nesta preparacao.

O codigo declara `instance/access_review/queue.sqlite3` (jobs: id, created, state,
payload) e `executions.sqlite3` (audit_execution: execution_id, occurred_at, status,
payload_json, created_at). JobStore faz admissao multiprocesso e prioridade mensal;
refresh/active podem reconciliar processos e gravar estados. Notifications._connect
pode criar SQLite e mudar journal_mode. O levantamento NAO importa esses modulos
ou chama seus leitores, pois esses caminhos nao sao somente leitura.

## Auditoria disponivel

```powershell
Set-Location 'C:\Automacao'
$py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
& $py -B -X utf8 scripts/database/audit_access_review_source.py
```

Abre somente arquivos existentes usando mode=ro, query_only e authorizer. Nao
cria arquivos ausentes ou faz checkpoint. Conta registros, estados conhecidos e
outros estados sem publicar seus valores; confere schema real, JSON objeto,
consistencia de id/status/created com as colunas, origem manual/mensal declarada,
presenca de metadados de executor externo e formatos de datas. Payloads completos
nao sao retornados ao Python: os testes JSON sao agregados dentro do SQLite.
Somente as duas colunas textuais de datas do registro de execucoes sao lidas em
lotes para classificar formato, sem exportar valores ou inferir fuso.

Limites: 100 mil registros por fonte, 512 MiB contando sidecars, dez segundos de
orcamento por conexao e 16 MiB por payload para inspecao JSON. Dados excedentes
nao sao truncados/migrados: o levantamento relata limite ou nao-inspecao. JSON
malformado e divergencias de colunas sao contados; auditoria_confirmada significa
leitura concluida, nao fonte integralmente validada ou liberada para carga.

Ausencia de arquivo e informada, nao interpretada como migracao/autoridade vazia.
Links/junctions sao rejeitados. SQLite pode usar bookkeeping WAL/SHM mesmo nessa
leitura; registros confirmados ainda no WAL precisam permanecer visiveis. Cada
banco tem um snapshot proprio; nao ha snapshot atomico entre as fontes.

Nao le credenciais, configuracoes de acesso, URLs assinadas, documentos, manifests
ou evidencias. Nao consulta processos externos, inicia revisoes, abre navegador,
importa aplicativo, muda configuracao ou consulta PostgreSQL/equipamentos.
Identidades, autores, caminhos, mensagens e valores de payload nao sao exportados.

## Contratos para a proxima implementacao

- Ordem FIFO e created original, exclusividade de admissao/consumo entre processos.
- Prioridade mensal, autoria e trigger, cancelamento, resultados e eventos.
- PAD/Automate e processos externos: nao presumir que PID ausente significa termino;
  nao reenviar uma revisao com resultado incerto ou perder seu token/cursor.
- Registro de execucoes idempotente e integracao com o sino.
- Manutencao/retencao e documentos: remover manuais de forma consistente, preservar
  mensais e autoria sem origem comprovada; manter autorizacao dos downloads.
- Nenhum segredo em claro no SQL; diagnosticar campos de acesso antes de converter.

## Retorno inicial do Rigel

O levantamento confirmou nove jobs (um completed, oito failed), sem queued/running,
todos declarados manuais, quatro com metadados Automate. Confirmou cinco registros
de execucao, todos FALHA. Schemas e correspondencias agregadas de id/status/datas
conferem. Esses estados vieram das fontes; a auditoria nao executou revisoes nem
causou as falhas. completed significa termino do job, nao aprovacao da revisao.
Nove jobs e cinco execucoes nao implicam correspondencia um a um.

## Modelo 052 e simulacao integral, ainda inativos

`services/access_review_history_repository.py` e a DDL 052 preparam tres tabelas:
marcador/contador de admissao, jobs e execucoes. Payloads JSON permanecem como
texto integral, preservando espacos, ordem de listas, eventos, resultados,
autoria e marcadores de processos. Colunas de identidade, estado, datas e ordem
sao conferidas contra esse conteudo. A ordem original rowid e preservada para
desempate FIFO; datas e offsets nao sao convertidos. Nao ha FK inventada entre
jobs e execucoes nem fusao de identidades. O repositorio ainda nao e usado por
consumidores de producao sem a selecao explicita descrita na etapa de integracao.

Execute somente a simulacao abaixo no Rigel:

```powershell
Set-Location 'C:\Automacao'
$py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
& $py -B -X utf8 scripts/database/simulate_access_review_history.py
if ($LASTEXITCODE -ne 0) { throw 'Simulacao nao confirmada. Envie o retorno.' }
```

As duas fontes devem existir e todos os jobs devem estar completed/failed.
O script abre SQLite somente leitura, valida payloads completos em memoria e
repete a leitura integral para detectar mudancas. Nao aciona reconciliacao de
processos ou PAD. Duas leituras iguais nao substituem pausa dos escritores nem
constituem snapshot atomico entre fontes. O limite integral e 64 MiB, alem dos
limites por fonte/registro ja descritos. Ausencia, limite ou incompatibilidade
interrompem a preparacao sem descartar registros.

Marcadores reconhecidos de senhas, tokens, URLs assinadas e campos tecnicos de
acesso bloqueiam a preparacao para mapeamento explicito ao DPAPI. Essa varredura
nao prova ausencia de segredos em texto arbitrario. Autoria de uma solicitacao
nao e credencial tecnica e permanece preservada. Nenhum payload e exibido.
O digest publicado abrange somente identidades, ordem, estados e datas; a
comparacao integral usa um fingerprint privado em memoria. O digest publicado
sozinho nao comprova equivalencia integral.

O repositorio permite inicializacao somente com destino vazio, jobs encerrados,
verificacao das fontes antes/depois e releitura integral na mesma transacao SQL.
Essa API nao e exposta pela simulacao. A DDL concede SELECT/INSERT e, na preparacao
do adaptador de runtime, UPDATE limitado a estado/payload/revisao/contador e
DELETE das duas tabelas de registros ao collector. A integracao da retencao com
os arquivos ainda precisa de implementacao.
Nenhuma DDL ou carga deve ser executada em producao nesta etapa.

Os 25 testes locais cobrem leitura SQLite/WAL, preservacao integral, bloqueio de
fontes ativas/alteradas, dados e marcadores invalidos, repeticao/autoridade parcial
e rollback do modelo de repositorio. O primeiro ensaio SQL nativo foi confirmado
no retorno descrito abaixo.
Este passo nao encerra manifests/documentos, arquivos de controle, agenda,
executor e retencao. A matriz integral continua registrando AlertAD, SofIA,
permissoes e demais fronteiras pendentes.

## Ensaio nativo isolado preparado

A simulacao integral executada no Rigel confirmou nove jobs (oito failed, um
completed), cinco execucoes FALHA, todas com job por ID exato, e quatro metadados
Automate. Nao encontrou marcadores bloqueantes e a segunda leitura conferiu.
Digest revisado: `29b7afb929b84788927dd2c62546f4086b0bb0774f5786833efd4a50fcb51dce`.

```powershell
Set-Location 'C:\Automacao'
$py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
& $py -B -X utf8 scripts/database/rehearse_access_review_history.py `
    --expected-digest '29b7afb929b84788927dd2c62546f4086b0bb0774f5786833efd4a50fcb51dce'
if ($LASTEXITCODE -ne 0) { throw 'Ensaio nao confirmado. Envie o retorno.' }
```

Solicita a senha SQL de sentinel_admin pelo popup existente. Cria um banco novo
`sentinel_access_review_rehearsal_<data_hora_ms>` a partir de template0, inicialmente
sem conexoes, revoga acesso PUBLIC antes de abri-lo e aplica a DDL 052 somente
nele. Nao aceita nome de destino informado pelo operador nem reutiliza banco.
Confere instancia, porta, data_directory, proprietario e ACL antes da carga.
As roles existentes sao utilizadas, sem alterar roles globais.

A transacao da carga usa SET LOCAL ROLE sentinel_collector para exercer as
permissoes da DDL. Confere os textos integrais apos INSERT, verifica as fontes
antes/depois e sempre executa rollback/close, inclusive em erro. Outra conexao
confere que as tres tabelas estao vazias. O schema vazio e o banco isolado sao
mantidos para diagnostico; dados reais nao sao confirmados por commit. O ensaio
nao restaura backup, consulta equipamentos, inicia jobs/PAD ou altera tarefas,
backend, documentos e manifests. Fontes SQLite continuam somente leitura.

Oito testes adicionais exercitam o fluxo, a recusa de destino arbitrario,
rollback em erro, conferencia final e diagnostico sanitizado. O Rigel confirmou
o ensaio no banco `sentinel_access_review_rehearsal_20261218_172653_669`:
payloads integrais conferem, permissoes collector exercitadas, rollback confirmado
e autoridade vazia. Nenhum dado real foi confirmado por commit. Nao repetir esse
ensaio: a etapa seguinte testa operacoes de runtime com registros sinteticos.

## Adaptador de runtime, ainda sem selecao em producao

`services/access_review_history_session.py` aceita apenas as consultas existentes
explicitamente enumeradas para JobStore, calendario e registros de execucao.
Valores seguem como parametros. O helper `sql_job_store` reutiliza as regras
atuais de admissao, prioridade mensal e reconciliacao, mudando somente a conexao.
Os consumidores agora consultam a selecao explicita descrita abaixo; nenhum
arquivo de selecao e criado nesta etapa. Leitores e escritores de producao
continuam no backend anterior enquanto ambos os arquivos estiverem ausentes.

Cada sessao usa transacao READ COMMITTED com advisory lock 052, conferindo
identidade e autoridade inicializada. O contador transacional de admissao substitui
rowid para desempate FIFO. Save preserva created e ordem originais; payloads novos
passam pelo mesmo validador de marcadores de acesso. Close sem commit reverte;
falha de commit e sinalizada como resultado incerto, sem repeticao automatica.
As sessoes sao curtas e incluem leituras sob a mesma cerca; impacto de contencao
precisa ser observado antes de uma futura ativacao.

O ensaio seguinte cria OUTRO banco novo restrito com a DDL atualizada, inicializa
uma autoridade vazia e confirma dados exclusivamente sinteticos:

```powershell
Set-Location 'C:\Automacao'
$py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
& $py -B -X utf8 scripts/database/rehearse_access_review_runtime.py
if ($LASTEXITCODE -ne 0) { throw 'Ensaio de runtime nao confirmado. Envie o retorno.' }
```

Exercita rollback/counter, disputa entre conexoes nativas, FIFO com created igual,
capacidade/exclusividade, janela mensal, preservacao PAD sem prova de termino,
cancelamento antes do consumo PAD, recuperacao de job interno, registro
idempotente e adaptacao ao sino. O leitor de resultado de parada e substituido
somente no ensaio por um resultado sintetico, sem criar flags de cancelamento
de producao. As funcoes
originais de notificacao recebem a sessao SQL somente por substituicao restrita
ao ensaio. Nenhum handler de revisao, PAD ou worker e iniciado, e nenhum processo
real e consultado. Tabelas e dois registros sinteticos finais ficam no isolado.
SQLite de producao, documentos, manifests e configuracao nao sao acessados.

Nove testes adicionais verificam a sessao e os fluxos existentes usando um driver
local substituto; esse driver nao comprova semantica PostgreSQL. A bateria de
75 testes locais passou com um teste ignorado; o comando acima e a verificacao
nativa complementar. Esse ensaio foi confirmado no Rigel no banco
`sentinel_access_review_rehearsal_20261218_174231_932`, incluindo concorrencia,
calendario, cancelamento, idempotencia, modelo final e ausencia de SQLite.
Nenhum job real foi executado. A etapa seguinte confere os consumidores e
a manutencao com SQL; auditoria do executor e corte continuam pendentes.

## Integracao dos consumidores e manutencao, ainda sem corte

`JobStore.connect`, o leitor/escritor de execucoes e a manutencao consultam
`services/access_review_history_storage.py`. Somente a raiz canonica
`instance/access_review` pode selecionar SQL; raizes de testes/homologacao e
arquivos alternativos continuam isolados. A selecao exige simultaneamente
`instance/access-review-storage.json` com `{"backend":"postgresql"}` e
`instance/access-review-sql-only.json` com `{"version":1}`, Rigel e modo production.
Parcialidade, chave duplicada, tipo incorreto, arquivo redirecionado ou excesso
de tamanho bloqueiam a operacao. Nao criar esses arquivos manualmente nesta fase.
Depois de selecionado, falha de SQL nao abre SQLite como alternativa.

Fila, calendario, CLI mensal, PAD e watchdog chegam ao mesmo JobStore. A consulta
de atualizacao somente de payload usada por PAD/watchdog tambem e aceita,
conferindo e preservando o estado atual. Falhas de fila/SQL recebem os codigos
amigaveis de banco ja utilizados pela aplicacao. A adaptacao do sino preserva
seu contrato de indisponibilidade sem recorrer ao SQLite.

No caminho SQL a manutencao le jobs e execucoes no banco, mesmo sem os arquivos
SQLite locais. Antes de remover uma manual vencida, adquire a cerca SQL e rele
os dois registros. Mudanca de conteudo, estado ativo, alias UUID ambiguo ou
origem mensal explicita interrompem a remocao antes dos arquivos. Job e execucao
sao excluidos juntos na mesma transacao depois da limpeza fisica. Um erro deixa
os registros SQL para nova conferencia/tentativa; remocao de arquivo nao tem
rollback transacional. Mensais, manuais recentes e origem desconhecida seguem
as regras atuais de preservacao. Os locks de admissao e execucao locais permanecem.

O novo ensaio usa os consumidores originais e a manutencao original com quatro
jobs/execucoes e manifests sinteticos em pasta temporaria. Apenas nesse processo
substitui a selecao e a fabrica de conexao, sem escrever flags na instancia real:

```powershell
Set-Location 'C:\Automacao'
$py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
& $py -B -X utf8 scripts/database/rehearse_access_review_consumers.py
if ($LASTEXITCODE -ne 0) { throw 'Ensaio dos consumidores nao confirmado. Envie o retorno.' }
```

Cria outro banco novo restrito com a DDL 052 atual, usando permissoes collector.
Confere atualizacao PAD de payload, sino, migracao de layout dos manifests
sinteticos e retencao de 45 dias. Uma manual antiga deve sair, mantendo mensal
antiga, manual recente e origem desconhecida: tres jobs e tres execucoes finais.
Nao abre fontes ou documentos reais, inicia PAD ou modifica o backend de producao.

A bateria local executou 104 testes sem falhas, com um ignorado por restricao
de criacao de symlink no Windows. Inclui falta parcial da selecao, SQL indisponivel,
origem mensal conflitante e falha fisica de limpeza seguida de nova tentativa.
Esse resultado usa driver substituto local; o comando acima verifica PostgreSQL.

Ainda faltam preparacao do corte/migracao retomavel, conferencia da conta e
ambiente do executor, manifests/arquivos de controle e verificacao visual dos
consumidores apos a ativacao. Os manifests sinteticos deste ensaio nao equivalem
a migracao dos manifests de producao para SQL nem a validacao dos downloads reais.

## Consumidores confirmados e preparacao do corte

O Rigel confirmou o ensaio dos consumidores no banco
`sentinel_access_review_rehearsal_20261218_175630_047`: JobStore, sino, payload PAD,
retencao de 45 dias e manifests sinteticos legiveis. Mensal antiga, manual recente
e origem desconhecida foram preservadas. Nao houve acesso a fontes/documentos
de producao nem alteracao do backend.

`migrate_access_review_history.py` prepara operacoes separadas de corte: simulacao,
`--check-database` somente leitura, copia congelada das DUAS bases SQLite com WAL,
preparacao da DDL 052 e carga unica no SQL. Nenhuma operacao seleciona backend.
A consulta de schema cruza information_schema com pg_catalog para nao confundir
objeto invisivel por falta de permissao com tabela ausente. Autoridade parcial
ou destino com registros sao recusados. Uma conferencia com copia congelada
compara todos os payloads textuais, nao somente o digest publico.

As operacoes de escrita exigem Rigel/producao em C:\Automacao, selecao SQL ainda
desativada, confirmacao explicita de outros escritores pausados e prova local de
web/tarefas/processos parados. A confirmacao de pausa externa nao substitui a
inspecao da recorrencia cloud/PAD; wrappers nao reconhecidos precisam de inventario.
As copias aceitam somente pasta `access-review-cutover-YYYYMMDD_HHMMSS_mmm`,
filha direta da raiz de backups Sentinel,
sem redirecionamento e com ACL privada. Arquivos sao reservados com criacao
exclusiva, nunca sobrescritos. Duas copias nao constituem snapshot atomico entre
bases: por isso escritores devem permanecer parados e o conteudo integral deve
conferir antes/depois. Uma copia incompleta permanece para diagnostico.

Uma carga exige copia privada, digest revisado, igualdade integral com as fontes
originais e destino inicial vazio. Reconfere escritores/fontes antes e depois da
gravacao na transacao. Erro durante carga e tratado como commit possivelmente
incerto: consultar SQL e comparar a copia antes de considerar outra gravacao.
Preparacao de schema e carga tambem exigem manifesto de backup existente, com
integridade do dump e pasta restrita conferidas pelo modulo de recuperacao.
Os dez testes adicionais cobrem schema oculto/parcial, leitura sem fontes,
equivalencia integral, bloqueio de replay, fontes alteradas e copia sem sobrescrita.

Execute agora APENAS o preflight de leitura:

```powershell
Set-Location 'C:\Automacao'
& '.\scripts\database\audit_access_review_cutover.ps1'
```

Ele informa somente se a conta atual confere com a web, tarefas/processos locais
reconhecidos, presenca do psycopg nos dois ambientes Python conhecidos e declaracao
de executor/conta no console. Nao publica contas, comandos completos ou segredos,
nao consulta o cofre tecnico e nao altera tarefas/processos. A consulta SQL usa a
credencial collector ja existente somente para leitura. Ambiente efetivo da web,
acao PAD e recorrencias cloud NAO sao comprovados pela configuracao do console.
Nao executar modos de escrita isoladamente: a orquestracao do corte e a pausa dos
escritores externos sao descritas na etapa seguinte.

## Corte da fila e historico preparado

O operador conferiu a acao PAD: chama `Executar-PAD.ps1` com o Python
`C:\Automacao\.venv31410\Scripts\python.exe`. Esse wrapper nao troca de conta.
Na sessao Windows usada pelo PAD, a mesma conta da web conseguiu acessar SQL
somente leitura. O schema 052 permanece ausente em producao antes do corte.
A conta diferente declarada no console nao foi usada para presumir a identidade
efetiva do processo, nem motivou troca de conta/credenciais de coleta.

`activate_access_review_history.ps1` exige PowerShell elevado na conta Windows
conferida para web/PAD. Antes de executar, pausar recorrencias cloud e novos
acionamentos PAD, e aguardar qualquer revisao/supervisor terminar. O script nao
desativa fluxo cloud, mata coletor, troca a conta do PAD ou executa revisao de teste.
O operador confirma a pausa externa no prompt `ATIVAR SQL`.

```powershell
Set-Location 'C:\Automacao'
& '.\scripts\database\activate_access_review_history.ps1'
```

O corte realiza:

1. Confere conta web, tarefas locais reconhecidas, ausencia de processo de revisao
   ativo, estado SQL e validacao integral do historico fechado.
2. Cria pasta privada `access-review-cutover-YYYYMMDD_HHMMSS_mmm` e contexto duravel,
   faz novo backup PostgreSQL e confere o manifesto/hash antes de parar a web.
3. Desabilita tarefas locais reconhecidas, preservando quais estavam habilitadas,
   para web e adquire locks de admissao, execucao e consumidor de fila. Uma revisao
   que apareca durante preflight interrompe o corte; nenhum executor e encerrado.
4. Congela ambas as bases SQLite, inclusive paginas confirmadas no WAL; guarda
   seus hashes privados e o digest limitado no contexto. Fontes originais ficam
   preservadas. Mudanca desde a conferencia inicial interrompe antes da carga.
5. Prepara 052, inicializa apenas autoridade vazia e compara conteudo integral
   SQL/copia/origem ainda com escritores pausados. Marca tentativa de carga no
   contexto antes de chamar SQL, para nao supor rollback apos erro de conexao.
6. Grava os dois arquivos de selecao somente depois da conferencia. Confere SQL
   exclusivo, libera locks, restaura tarefas anteriormente habilitadas e inicia
   web, conferindo `/healthz` HTTP 200 e SQL novamente sem ler SQLite original.

O script nao aciona tarefas mensais explicitamente: apenas restaura habilitacao
anterior. Recorrencias cloud continuam sob pausa externa ate a conferencia visual.
Depois do sucesso, conferir fila/historico, sino e downloads existentes antes de
retomar essas recorrencias. Nao iniciar uma revisao completa apenas para testar
a migracao. HTTP 200 e sondagem SQL nao comprovam por si todos os fluxos visuais.

Se houver falha antes da tentativa de carga, o script procura restabelecer as
tarefas anteriores. Se carga puder existir e SQL nao estiver selecionado, mantem
escritores pausados. Se SQL ja estiver selecionado, preserva essa autoridade;
nao apaga flags nem retorna automaticamente ao SQLite.

Retomada usa a MESMA pasta exibida no retorno, nunca uma nova copia de origem:

```powershell
& '.\scripts\database\activate_access_review_history.ps1' `
    -Retomar -BackupDirectory 'E:\Sentinel\PostgreSQL\backups\access-review-cutover-YYYYMMDD_HHMMSS_mmm'
```

Valida conta/contexto, backup e hashes das duas copias antes de prosseguir. Consulta
SQL antes de gravar: carga existente e comparada, sem reinicializacao; destino
comprovadamente vazio pode receber a unica carga pendente. Antes de selecionar SQL,
origem SQLite atual tambem deve continuar igual a copia: gravacao tardia de um
escritor antigo interrompe a retomada. Se SQL ja estiver selecionado e validado,
restabelece web/tarefas e confere HTTP sem repetir pausa/copia/carga. Autoridade
atual nao e comparada ao SQLite obsoleto depois de selecionada.

Treze cenarios executam o fluxo PowerShell com fronteiras externas simuladas:
carga nova, ausencia de tarefas locais, pausa/copia/backup em ordem, cancelamento,
backup/parada com erro, executor ativo, commit incerto, comparacao divergente,
retomada de carga existente/vazia, flags parciais e hash/flag incorretos. Testes
complementares conferem sondagem SQL sem SQLite e bloqueio de origem alterada
apos commit anterior. A ativacao real depende do retorno do Rigel.

Esse corte migra fila e registros de execucao. Manifests, evidencias, controles
de recuperacao e configuracoes de executor ainda exigem a classificacao/migracao
registrada na matriz integral; esta etapa nao declara toda Revisao de Acessos
ou todo o Sentinel concluido.
