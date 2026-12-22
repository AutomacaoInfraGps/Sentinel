# Agendamentos, tentativas e rascunhos de firmware

## Ativado no Rigel em 18/12/2026

Carga confirmada de 10 agendamentos e 10 tentativas, revisao 1, com comparacao
integral e 10 referencias historicas DPAPI conferidas. SQL exclusivo selecionado,
sem fallback SQLite; HTTP 200 e tarefa worker com resultado 0. A listagem do
historico exibiu os 10 registros no navegador. Detalhes, tentativas expandidas e
abertura dos logs ainda nao foram confirmados visualmente.

Preparacao: `E:\Sentinel\PostgreSQL\backups\switch-jobs-cutover-20261218_101159_490`.
Backup: `sentinel-20261218T131201562780Z.dump`, 75 tabelas, 652007 bytes;
integridade conferida, sem declarar restauracao desse novo dump. Origens e
artefatos anteriores preservados. Os comandos de ensaio/ativacao abaixo sao o
procedimento documentado, nao uma solicitacao para repetir a carga concluida.

## Fonte confirmada no Rigel em 17/12/2026

A auditoria de leitura confirmou schema compativel e dez agendamentos encerrados:
tres cancelados, tres concluidos e quatro falhos. Existem dez tentativas, sendo
tres concluidas e sete falhas. Nenhuma tentativa esta sem agendamento.
Rascunhos, jobs scheduled/running/needs_review e blobs DPAPI retidos: zero no
snapshot auditado. Datas declaradas possuem fuso; tres jobs nao tem inicio,
o que e preservado, sem inventar execucao para cancelamentos.

Esse resultado nao pausa escritores ou autoriza corte em outro momento.
Uma transferencia/flash nunca pode ser repetida apenas para testar persistencia.

## Modelo normalizado preparado, ainda inativo

051 prepara quatro tabelas privadas do collector:

- switch_update_jobs_runtime: versao, revisao e contador de tentativas;
- switch_update_jobs: campos operacionais do agendamento, com identidade original;
- switch_update_job_attempts: IDs originais, vinculo FK e numero da tentativa;
- switch_update_firmware_drafts: metadados dos rascunhos.

Nao ha concessao para reader/api/PUBLIC nem DELETE de historico. UPDATE e
limitado aos campos mutaveis da maquina de estados existente; drafts podem ser
inseridos/removidos. Indices preservam consultas por status, horario e regional;
indice parcial impede dois jobs ativos para o mesmo host textual exato.

Datas permanecem textuais, com fuso validado e sem conversao silenciosa. A
colacao C preserva comparacoes textuais usadas pelo SQLite. O contador original
de sqlite_sequence e preservado mesmo quando maior que o ultimo ID presente.
Novas tentativas usarao incremento transacional de uma linha de controle, sem
rebase de sequencia fora da transacao. Nenhum desses escritores foi ativado.

Username tecnico e credential_blob nao existem como valores no modelo SQL:
apenas username_ref/credential_ref. A identidade do solicitante owner continua
como autoria operacional. As referencias tecnicas devem apontar para armazenamento
DPAPI protegido, respeitando o escopo de maquina e compatibilidade anterior.
Os callbacks obrigatorios de verificacao impedem inicializar referencias nao
preparadas. Esta entrega nao grava ou migra o cofre e nao resolve seus segredos.

O repositorio valida formas/tipos, identidades, referencias e vinculos; escreve
historico uma unica vez, sob advisory lock, e compara integralmente os campos
gravados antes de confirmar. Fonte alterada, referencia pendente ou leitura
final divergente cancela a transacao inteira. Nenhum campo e preenchido,
normalizado ou truncado na conversao. O limite de tamanho gera erro, nao perda.

## Simulacao de leitura disponivel

```powershell
Set-Location 'C:\Automacao'
$py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
& $py -B -X utf8 scripts/database/simulate_switch_update_jobs.py
```

O script abre SQLite existente com mode=ro, query_only e authorizer, incluindo
dados em WAL. Nao importa o scheduler, nao cria bancos, aplica DDL, grava cofre,
inicializa filas ou consulta equipamentos. Le os campos de historico em memoria;
username tecnico e separado do payload SQL e nunca impresso. Blobs de senha
retidos ou jobs/rascunhos ativos bloqueiam esta primeira conversao de historico,
em vez de serem descartados. Isso nao altera as capacidades do agendador atual.

A saida contem contagens e digest limitado a identidades, estados, datas,
referencias e contador. Textos arbitrarios e valores de acesso nao fazem parte
desse digest publico. Um fingerprint privado em memoria inclui todos os campos
da fonte, inclusive usernames, para verificacao posterior; nunca e exportado.
Igualdade do digest publico nao comprova igualdade integral de mensagens/hosts.

## Ensaio disponivel na copia restaurada existente

O banco `sentinel_restorecheck_20261217_185606010571` ja foi criado e validado
na restauracao do backup. O ensaio de jobs exige nome isolado permitido, owner
sentinel_admin, PUBLIC sem CONNECT, porta 5433/diretorio Sentinel e nenhuma
outra conexao no destino durante preparacao. Nao cria ou restaura outro banco.

```powershell
Set-Location 'C:\Automacao'
$py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
& $py -B -X utf8 scripts/database/rehearse_switch_update_jobs.py `
    --isolated-db sentinel_restorecheck_20261217_185606010571
```

A janela pede a senha SQL de sentinel_admin. O script aplica 051 apenas nessa
copia, ou aceita schema ja preparado e vazio com as colunas esperadas. Protege
e confere usernames em memoria usando o mesmo escopo de maquina/entropy do
agendador; nao importa o scheduler nem grava o cofre de producao.

A carga preserva todos os campos e e integralmente revertida. Um teste nativo
incrementa o contador de tentativas dentro da mesma transacao antes do rollback.
Depois, exige as quatro tabelas vazias e hashes de todas as tabelas do banco
iguais aos valores anteriores a carga. O schema novo permanece somente no
banco isolado; as 75 tabelas anteriores nao sao alteradas. Nenhum job ou worker
e executado e nenhuma flag e criada. Falhas mostram etapa/SQLSTATE sanitizados.

Esse ensaio comprova a conversao SQL/rollback do historico fechado, nao novas
execucoes, concorrencia entre workers ou acesso ao cofre persistente. O destino
isolado fica preservado. Repeticao so e aceita com schema compativel e vazio.

## Pendencias antes da ativacao

### Resultado do ensaio e componentes seguintes

Ensaio informado pelo operador: 10 agendamentos (3 completed, 3 cancelled,
4 failed), 10 tentativas e nenhum rascunho. Modelo normalizado, contador
transacional e rollback conferidos no banco restaurado isolado. Nenhum dado
foi confirmado na producao e nenhum cofre persistente foi modificado.

`services/switch_update_jobs_vault.py` prepara o cofre dedicado, usado pelo
agendador somente com selecao SQL explicita. Usa DPAPI de maquina e a entropy do agendador existente;
nao mistura o arquivo com o cofre CurrentUser do restante do Sentinel.
Exige pasta previamente restrita por ACL a conta atual, SYSTEM e Administrators,
verifica owner/ACL dos arquivos e rejeita redirecionamentos. Acesso do worker
real ainda precisa ser conferido antes da ativacao. O modulo nao cria permissoes.

Referencias existentes so sao aceitas se o valor exato conferir. Um lote
divergente falha inteiro antes de gravar. Repetir a mesma preparacao nao
reescreve o arquivo. Usuario tecnico fica protegido; o blob de senha ja
protegido pelo agendador e encapsulado sem descriptografar a senha. Referencias
preparadas sao preservadas em rollback/commit incerto; nao apagar automaticamente
uma credencial que possa ter sido referenciada pelo banco.

`services/switch_update_jobs_session.py` e um adaptador para o SQL
existente do scheduler. Traduz nomes/parametros, preserva acesso a linhas por
nome ou posicao, exige autoridade inicializada e usa o mesmo advisory lock de
051 em transacoes de escrita. BEGIN IMMEDIATE mantem o lock ate commit/rollback;
close de transacao pendente sempre solicita rollback. Apenas referencias sao
enviadas nas colunas de credenciais. Nao abre SQLite ou cria flag de backend.

Os testes locais cobrem erros/commit incerto, lote atomico, cofre idempotente,
contrato de linhas e transacoes, alem dos testes atuais de scheduler/worker/rotas.
O ensaio nativo da sessao foi confirmado no banco isolado
`sentinel_switch_jobs_rehearsal_20261218_104729_179`: commit/releitura, rollback,
disputa entre conexoes, host duplicado, contador e DPAPI conferidos com permissoes
collector. A selecao SQL de producao e a conta do worker ainda nao foram alteradas.

O ensaio da sessao nao substitui a conferencia dos fluxos completos do scheduler.
Na entrega da integracao passaram 184 testes locais direcionados de persistencia,
scheduler, worker, backend HTTP, executor e leitores de inventario. A suite de
frontend que importa web_config integralmente nao foi executada nesse harness:
ela exige a configuracao completa da aplicacao; o stub local nao possui
REPLICACAO_JSON. O ensaio nativo abaixo e a proxima conferencia operacional.

O primeiro ensaio do scheduler interrompeu em `scheduler_core_e_recuperacao`,
com `dados_invalidos`: a traducao SQL rejeitava ponto e virgula dentro do texto
literal da mensagem de recuperacao. A validacao agora distingue literais SQL
de delimitadores/comentarios externos e rejeita tambem aspas nao terminadas.
Os testes cobrem a consulta real de recuperacao e passam o fluxo sintetico
completo pelo tradutor, alem do oracle SQLite. Essa verificacao local nao
substitui o PostgreSQL nativo. Nenhuma flag de producao foi alterada pela correcao.

### Ensaio da sessao SQL e cofre sinteticos (ja confirmado)

```powershell
Set-Location 'C:\Automacao'
$py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
& $py -B -X utf8 scripts/database/rehearse_switch_jobs_session.py
```

Pede senha SQL de sentinel_admin. Cria um NOVO banco com nome gerado
sentinel_switch_jobs_rehearsal_*, inicialmente sem conexoes, retira CONNECT de
PUBLIC e so entao permite conexoes. Aplica apenas 051. Nao recebe nome de
destino do operador, nao altera o restorecheck anterior e nao le historico real.
As operacoes de dados usam SET LOCAL ROLE sentinel_collector para conferir os
privilegios reais de 051. O cofre de teste e criado numa subpasta nova e restrita
do diretorio de backups automaticos, com dados sinteticos. Banco e cofre de
teste ficam preservados; nao ha exclusao automatica.

O ensaio confere rollback de criacao, commit/releitura, disputa pelo advisory
lock entre duas conexoes, bloqueio de host duplicado, contador de tentativas,
referencias DPAPI, conclusao e cancelamento. Ha commits de dados sinteticos
somente no banco novo. Nao importa o scheduler, executa jobs ou consulta switches.
Nao cobre ainda regras CORE, retry/recovery do scheduler completo, contas do
worker ou limpeza de senha na producao. Web, worker e backend ficam como estavam.

### Integracao do scheduler com selecao explicita

`switch_update_jobs_storage.py` exige os dois arquivos de selecao, validos e sem
chaves duplicadas, Rigel/producao e inventario 050 ja selecionado. Com ambos
ausentes mantem o comportamento anterior; selecao parcial, invalida ou falha SQL
interrompe a operacao, sem SQLite. Um objeto scheduler que ja selecionou SQL
recusa tambem o desaparecimento posterior de ambos os arquivos.

O bootstrap SQL confere a autoridade existente em vez de executar DDL SQLite.
Web e worker usam o mesmo `_connect`; nenhum arquivo de selecao e criado por
esta entrega. O historico usa uma transacao de leitura para contagem e pagina;
os usuarios sao resolvidos em lote por consulta, sem cache global de plaintext.
A serializacao publica nao solicita o blob de senha apenas para remove-lo depois.

A recuperacao de interrupcao atualiza job e tentativas na mesma transacao.
Commit incerto na criacao preserva o firmware/rascunho; erro de persistencia na
execucao preserva artefatos e nao vira falha de switch com retry automatico.
O blueprint devolve JSON 409 para conflito e 503 para indisponibilidade SQL;
um commit incerto e informado como possivelmente gravado, sem sugerir repeticao.

Depois de um commit confirmado que retira a referencia de senha, uma nova
transacao adquire o fence e confere estado final/revisao e referencia NULL antes
de apagar apenas a senha do cofre. Username historico permanece. Falha de limpeza
gera aviso e nova tentativa na manutencao (intervalo minimo 60s); nao transforma
uma acao SQL ja confirmada em erro de gravacao para o chamador.

### Proximo ensaio: fluxos completos com execucao simulada

```powershell
Set-Location 'C:\Automacao'
$py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
& $py -B -X utf8 scripts/database/rehearse_switch_jobs_scheduler.py
```

Pede senha SQL de sentinel_admin. Cria outro banco/cofre privado sintetico com
o mesmo isolamento do ensaio anterior. Usa os metodos reais do scheduler e SQL
051 com role collector; somente assessor, validacao de acesso, executor e
registro do inventario 050 sao substituidos por funcoes sinteticas. Nao importa
web_config, inicia worker ou thread, altera flags ou consulta equipamentos.

Confere criacao, cancelamento, rascunhos/expiracao, CORE esperando revisao,
recuperacao, tres tentativas de CORE, sucesso/falha/revisao, historico/filtro,
remocao final de senhas DPAPI, ausencia de SQLite e modelo normalizado final.
Os artefatos falsos ficam em pasta irma do cofre, ambos com ACL privada. Logs,
arquivos, banco e cofre de ensaio sao mantidos para conferencia. Nenhum job real
e executado e o inventario 050 de producao nao recebe resultados ficticios.

O operador confirmou o ensaio completo no banco isolado
`sentinel_switch_jobs_rehearsal_20261218_111355_775`: todos os indicadores
confirmados, seis execucoes sinteticas, senhas finais removidas, modelo SQL
conferido e nenhum SQLite criado ou equipamento consultado.

## Ativacao coordenada disponivel

Preparacao validada por 211 testes locais direcionados, incluindo execucao do
workflow PowerShell real com fronteiras de producao substituidas por fakes:
carga nova, retomada de commit existente, commit incerto, divergencia integral,
falha de backup/parada, worker ocupado e SQL posterior ja em uso. A copia SQLite
tambem foi testada com registros confirmados ainda no WAL. Isso nao afirma que
a ativacao de producao ja ocorreu.

Publicar os scripts novos e executar em PowerShell elevado no Rigel, na mesma
conta Windows da web e do worker:

```powershell
Set-Location 'C:\Automacao'
& '.\scripts\database\activate_switch_update_jobs.ps1'
```

O preflight exige tarefas existentes e habilitadas, mesma conta Windows, acao,
diretorio/runtime reconhecidos e testa SQL com o Python efetivamente escolhido
pelo worker (direto ou pelo batch). Nao altera as acoes ou credenciais Windows
das tarefas. Historico com job agendado, executando, em revisao, draft ou senha
retida bloqueia este primeiro corte antes da pausa; nao descarta esses estados.

No Rigel, o diagnostico confirmou SQL/DPAPI em `.venv31410` e ausencia de psycopg
em `.venv`. O batch `executar_switch_update_worker.bat` agora prioriza
`.venv31410`, seguido dos fallbacks existentes `.venv` e `venv`. O preflight
le a mesma ordem do batch e testa o interpretador escolhido antes de pausar
qualquer tarefa. A regressao cobre `cmd.exe` sem working directory e os dois
ambientes presentes. Nenhum pacote e instalado ou credencial recadastrada.

Mostra o resumo atual e pede ATIVAR SQL. Faz novo backup PostgreSQL usando a
credencial DPAPI ja existente, confere o manifesto/hash, desabilita o worker e
aguarda terminar, sem Stop-Process/Stop-ScheduledTask para o worker. Desabilita
web, para pelo servico existente e mantem a trava de arquivo do worker durante
todo o corte. Cada operacao de escrita do helper reconfirma tarefas/web paradas.

Cria `E:\Sentinel\PostgreSQL\backups\switch-jobs-cutover-<data>` com ACL privada.
Congela SQLite pela API backup, incluindo WAL confirmado; confere a fonte antes
e depois sem alterar seus dados. Copia e contexto ficam privados; o contexto
contem hash de integridade da copia e nomes dos backups, sem valores de acesso.
Prepara usernames historicos em cofre dedicado DPAPI, idempotente e sem substituir
referencias divergentes. Nao importa senhas ativas, pois a fonte precisa estar
fechada. DDL 051 so e aplicado se ainda ausente; pede a senha SQL de sentinel_admin.

Consulta destino antes de inicializar. Carga so em quatro tabelas vazias,
conferindo todos os campos, contador, referencia/valor DPAPI e estabilidade
integral da fonte. Consulta novamente SQL depois do commit e so entao cria a
selecao SQL exclusiva. A comparacao do bootstrap exige revisao 1. Arquivos
SQLite, logs e firmware nao sao removidos ou renomeados automaticamente.

Libera a trava, habilita tarefas, inicia web e dispara uma passagem normal do
worker. Exige HTTP 200, uma nova execucao concluida da tarefa com resultado 0
e nova leitura primaria SQL/DPAPI. Isso nao testa uma atualizacao real de switch;
o navegador/historico ainda precisa de conferencia. O dump novo tem integridade
conferida; nao e declarada uma nova restauracao testada desse dump.

Falha antes de tentativa de carga reabilita tarefas e, se pausada, solicita
reinicio da web anterior. Depois de tentativa de carga ou commit incerto nao
reinicia escritores sobre SQLite. Preserva contexto, cofre e banco para leitura.
Retomada sempre consulta SQL antes de qualquer nova gravacao:

```powershell
& '.\scripts\database\activate_switch_update_jobs.ps1' -Retomar `
    -BackupDirectory 'E:\Sentinel\PostgreSQL\backups\switch-jobs-cutover-<pasta informada>'
```

Exige contexto privado completo, mesma conta/tarefa/origem, backup valido e
copia com hash original. Se a carga ja existe, nao chama initialize novamente;
confere o conteudo e conclui a selecao. SQL ja selecionado com revisao posterior
e somente auditado, sem parar/recarregar ou comparar a fonte antiga com dados
novos. Nao editar flags ou apagar arquivos para contornar uma falha.

Artefatos/logs continuam arquivos; copiar seus caminhos nao migra seus conteudos,
conforme a matriz de escopo integral.

Antes do corte: ensaio SQL isolado com copia congelada, comparacao de todos os
campos e rollback; verificacao de leitores/escritores e credenciais; backup;
pausa coordenada de web e worker sem execucao em andamento; carga uma vez;
conferencia e ativacao controlada. Ao final validar novas publicacoes e uso nas
telas. Os demais grupos seguem na matriz de escopo integral.
