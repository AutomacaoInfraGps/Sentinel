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

O volume real das duas bases aguarda retorno do Rigel. Este auditor nao encerra
o levantamento de manifests/documentos, arquivos de controle, agenda e executor.
Nao criar DDL nem carregar dados em producao nesta etapa. A matriz integral
continua registrando AlertAD, SofIA, permissoes e demais fronteiras pendentes.
