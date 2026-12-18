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
JobStore, notifications, queue, manutencao ou executor.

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
Essa API nao e exposta pela simulacao. A DDL concede somente SELECT/INSERT ao
collector; operacoes de runtime e retencao ainda precisam de implementacao.
Nenhuma DDL ou carga deve ser executada em producao nesta etapa.

Os 25 testes locais cobrem leitura SQLite/WAL, preservacao integral, bloqueio de
fontes ativas/alteradas, dados e marcadores invalidos, repeticao/autoridade parcial
e rollback do modelo de repositorio. O SQL nativo ainda aguarda ensaio isolado.
Este passo nao encerra manifests/documentos, arquivos de controle, agenda,
executor e retencao. A matriz integral continua registrando AlertAD, SofIA,
permissoes e demais fronteiras pendentes.
