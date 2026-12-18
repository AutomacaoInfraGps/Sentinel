# Agendamentos, tentativas e rascunhos de firmware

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

`services/switch_update_jobs_vault.py` prepara o cofre dedicado, ainda sem
integracao ativa. Usa DPAPI de maquina e a entropy do agendador existente;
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

`services/switch_update_jobs_session.py` e um adaptador inativo para o SQL
existente do scheduler. Traduz nomes/parametros, preserva acesso a linhas por
nome ou posicao, exige autoridade inicializada e usa o mesmo advisory lock de
051 em transacoes de escrita. BEGIN IMMEDIATE mantem o lock ate commit/rollback;
close de transacao pendente sempre solicita rollback. Apenas referencias sao
enviadas nas colunas de credenciais. Nao abre SQLite ou cria flag de backend.

Os testes locais cobrem erros/commit incerto, lote atomico, cofre idempotente,
contrato de linhas e transacoes, alem dos testes atuais de scheduler/worker/rotas.
O adaptador ainda requer ensaio PostgreSQL nativo dos fluxos de execucao e
concorrencia. Isso e diferente do ensaio de conversao de historico ja concluido.
Ainda faltam integracao ativa, retirada de senhas apos conclusao SQL confirmada,
verificacao do custo de leitura do cofre e validacao da conta do worker.

O conjunto local dessa preparacao passou em 108 testes, incluindo os testes
existentes do scheduler, worker e backend. Isso nao substitui o ensaio nativo.

### Proximo ensaio: sessao SQL e cofre sinteticos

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

Esta preparacao NAO muda _connect, o banco SQLite, as rotas ou o worker. Nao
executar 051 em producao nesta etapa. Ainda precisamos preparar o armazenamento
DPAPI das referencias, o adaptador SQL do agendador, consultas do historico e
reivindicacao atomica de jobs/concorrencia, preservando as regras atuais.
Conferir tambem artefatos/logs, acesso aos arquivos e limpeza/retencao, sem
declarar que copiar seus caminhos migrou seus conteudos.

Antes do corte: ensaio SQL isolado com copia congelada, comparacao de todos os
campos e rollback; verificacao de leitores/escritores e credenciais; backup;
pausa coordenada de web e worker sem execucao em andamento; carga uma vez;
conferencia e ativacao controlada. Ao final validar novas publicacoes e uso nas
telas. Os demais grupos seguem na matriz de escopo integral.
