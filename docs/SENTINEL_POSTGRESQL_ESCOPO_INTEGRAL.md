# Escopo integral de persistencia do Sentinel

## Decisao do responsavel em 17/12/2026

As unicas excecoes autorizadas sao contatos SLA na planilha Excel compartilhada
e credenciais protegidas pelo DPAPI. Manter agendamentos/historico de firmware
no SQLite foi uma limitacao da etapa 050, nao uma decisao do responsavel.
Em 18/12/2026, esses agendamentos/historico foram ativados em SQL (051), com
10 jobs, 10 tentativas, DPAPI, HTTP/worker e listagem visual conferidos. O mesmo
criterio de migracao vale para os registros ainda mantidos em SQLite ou JSON.

O conjunto anterior de 14 autoridades foi acrescido das autoridades 051 e 052.
A auditoria `audit_primary_persistence.py` agora confere 16 fronteiras, nao o aplicativo inteiro.
Seu sucesso nao encerra as pendencias abaixo. Ela agora diferencia excecoes
autorizadas de persistencias fora dos dominios conferidos que ainda precisam migrar.

## Matriz unica das fronteiras identificadas no codigo

| Grupo | Evidencia atual | Proxima conferencia | Contratos a preservar |
| --- | --- | --- | --- |
| Agendamentos e historico de firmware | 051 ativado em PostgreSQL exclusivo; 10 jobs/10 tentativas e listagem conferidos; arquivos anteriores preservados | Detalhes/tentativas e abertura dos logs ainda sem conferencia visual; nao repetir carga | Nao repetir flash; exclusao mutua; CORE/retry; revisao manual; retencao e DPAPI |
| Revisao de Acessos | 052 ativado em PostgreSQL exclusivo em 18/12; fila/historico e comparacao integral conferidos; originais SQLite preservados | Em 21/12, acesso SQL/DPAPI confirmado na conta real do PAD; credenciais web cadastradas nessa conta. Configuracoes 054-057 ativadas em 23/12; revisao real e downloads aguardam teste do Jr. Manifests/controles permanecem pendentes | Admissao multiprocesso, prioridade mensal, cancelamento, autoria, evidencias, autorizacao de downloads e limpeza consistente |
| AlertAD V1 | Ativado no Rigel em 28/12: PostgreSQL exclusivo, 43 eventos/215 entregas sent, checkpoint e copia integral preservados; worker SQL, leitura Event Log, leitor web e HTTP confirmados | Nao repetir carga; acompanhar painel/sino e entregas habituais. Pasta alertad-v1-cutover-20261228_100441_995 | Bookmarks, deduplicacao, claims incertos, concorrencia, limites de retentativas e continuidade |
| AlertAD V2 | Producao ainda SQLite. Modelo 063, captura 064, recuperacao/retencao 065, efeitos 066 e diretorio/mailbox 067 aprovados em isolados nativos | Proximo: escopo, health por componente, publicacao/painel/sino e detalhes paginados 068 em nova copia. Integracao do worker, admissao web/roles, carga real e corte continuam pendentes; nao repetir etapas aprovadas | Captura, correlacao, cursor, journal, recuperacao de falhas e leituras consistentes |
| SofIA dentro do Sentinel | chat_requests.py e service_auth.py usam SQLite; audit.py grava arquivo | Configuracao efetiva de requisicoes, nonces, cursores e auditoria | Titularidade de requisicao, cancelamento, TTL, idempotencia e protecao antirreplay HMAC |
| Permissoes regionais | Ativacao Rigel confirmada na revisao 1, comparacao integral, PostgreSQL exclusivo e HTTP 200. Pagina administrativa acessada | Conferir escopo/CRUD e desempenho apos correcao das leituras repetidas por requisicao. Nao repetir carga | AD, aprovacoes, autoria, auditoria e escopo por regional; indisponibilidade nunca pode ampliar acesso |
| Manutencao AD V1 | PR 17 integrado; diario actions/outbox JSONL e entregas SQLite; modulo sem ativacao automatica | Identificar estado/configuracao e tarefas efetivamente ativados; nao iniciar rotinas para levantar dados | Intencao duravel, resultado incerto, protecao DC/RODC, destinatarios Infra e ausencia de reenvio |
| Diagnosticos de Replicacao AD | PR 16 integrado; resumo continua SQL e detalhes privados ficam em instance/replication-ad/report.json | Conferir uso ativo e volume dos detalhes, sem executar nova coleta | Correspondencia entre ciclo privado e resumo SQL, falhas independentes, datas e ultima captura valida |
| Demais configuracoes, fluxos e relatorios | Escritores de arquivos no codigo e armazenamento do navegador | Classificar dados mestres, historicos, cache, logs, exportacoes e bootstrap | Preservar integracoes, autoria, rotas, semantica de datas e recuperacao; nao promover cache antigo a fonte |

Essa matriz e um registro vivo. Os grupos foram identificados no codigo, mas
seu uso ativo e o volume no Rigel ainda precisam de conferencia. Em 23/12/2026,
o responsavel confirmou que AlertAD V1 e V2 devem continuar funcionando.
O levantamento separado dos dois esta em
[SENTINEL_POSTGRESQL_ALERTAD.md](SENTINEL_POSTGRESQL_ALERTAD.md).
Isso ainda exige conferir instancias e configuracoes efetivas. Bancos PostgreSQL proprios da SofIA
e integracoes externas precisam ser identificados, nao duplicados ou movidos
sem conferir seus contratos. Isso nao cria uma nova excecao de persistencia.

Artefatos e configuracoes tambem entram no levantamento. Diferenciar arquivos
de distribuicao/exportacao de registros que sustentam o aplicativo; nenhum
registro e considerado dispensado da migracao simplesmente por estar em um
arquivo. O tratamento so fica encerrado com leitores/escritores e recuperacao
conferidos. Credenciais nao devem ser copiadas em claro para o PostgreSQL.

## Levantamento sem executar o aplicativo

`audit_remaining_persistence.py` examina fontes Python/JS rastreadas pelo Git.
Classifica tambem os novos modulos de manutencao AD e diagnosticos de replicacao.
Fontes PowerShell nao sao examinadas por essa ferramenta; a limitacao e explicita
no resultado e exige revisao separada dos escritores JSONL.
Identifica candidatos por chamadas SQLite, escritores JSON/arquivos e storage
do navegador, agrupados por modulo. Nao importa o aplicativo, inicializa banco,
le configuracoes/credenciais ou abre dados de producao. Le apenas codigo.

O levantamento local inicial examinou 343 arquivos selecionados, sem falhas de
leitura/parse. Ocorrencia de I/O nao comprova uso ativo: inclui leitores SQLite,
legados com backend SQL selecionado, caches e artefatos. Ausencia de ocorrencia
tambem nao comprova completude; chamadas indiretas, integracoes e fluxos exigem
revisao. Nao tratar a contagem de chamadas como quantidade de bancos ou pendencias.

Permissoes regionais ja tiveram ativacao conferida; nao repetir esse corte.
As seis configuracoes operacionais da Revisao de Acessos estao documentadas em:
[SENTINEL_POSTGRESQL_REVISAO_ACESSOS_CONFIGURACOES.md](SENTINEL_POSTGRESQL_REVISAO_ACESSOS_CONFIGURACOES.md).
O retorno do Rigel confirmou cinco configuracoes presentes e SharePoint ausente;
os ensaios nativos de carga, leitores, proveniencia/retencao e corte conjunto
passaram. Foram conferidos quatro snapshots historicos e 12 marcadores de
ausencia, carga atomica, selecao temporaria, edicao CAS e preservacao das outras
83 tabelas no ensaio completo. Em 23/12, a retomada de producao confirmou carga
integral, revisao 1, PostgreSQL exclusivo e HTTP 200. A conferencia posterior
com --require-selected confirmou leitura SQL sem JSON operacional. O teste
real pelo PAD e downloads ficaram com o Jr, por decisao do responsavel;
nao repetir a carga. Manifests e demais controles continuam pendentes.
Nao interpretar o ensaio isolado como ativacao ou migracao integral concluida.

```powershell
Set-Location 'C:\Automacao'
$py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
& $py -B -X utf8 scripts/database/audit_remaining_persistence.py
& $py -B -X utf8 scripts/database/audit_switch_update_jobs_source.py
```

O segundo comando abre somente o SQLite existente dos agendamentos, em modo
ro/query_only e com authorizer. Usa o schema real esperado, agregado por estado,
vinculos de tentativas e formatos de datas. Blobs sao contados por presenca e
tamanho positivo dentro do SQLite: seus bytes nao sao retornados ao Python,
decifrados ou exportados. Nao le host, URL, usuario, mensagens, arquivos de
firmware ou logs. Nao importa o scheduler nem executa equipamentos.

SQLite pode utilizar bookkeeping WAL/SHM mesmo na leitura. Nao usar immutable=1
porque ocultaria publicacoes ainda em WAL. Um snapshot do auditor nao pausa o
worker; running=0 nao e suficiente para autorizar corte posterior.

## Ordem e criterios de ativacao

1. Consolidar os resultados do Rigel e atualizar a matriz, inclusive os demais
   candidatos. Nao deixar a lista depender apenas dos dominios ja migrados.
2. Para cada fronteira, preservar identidades, dados, datas, vinculos e regras;
   separar referencias operacionais SQL de segredos DPAPI. O firmware atual
   usa protecao de maquina e aceita blobs antigos de usuario: nao trocar essa
   semantica silenciosamente nem exigir redigitar credenciais existentes.
3. Testar repositorio e estados com dados sinteticos, concorrencia e falhas;
   conferir telas, APIs, jobs e integracoes. Testes nunca executam flash real.
4. Ensaiar copia congelada em banco isolado com contagens e comparacao integral;
   nao executar worker/coletores contra a copia e nao alterar o banco real.
5. Na ativacao, conferir backup e escritores pausados numa fronteira segura.
   Nao cortar com transferencias/flash em andamento nem reenfileirar jobs de
   resultado incerto. Inicializar uma vez, validar, selecionar SQL e reiniciar
   somente os processos necessarios. Nao perder o estado ao recuperar o worker.
6. Validar publicacao nova, uso nas telas e rotina de backup; manter originais
   e evidencia do corte. Reversao exige reconciliar escritas posteriores, nao
   simplesmente voltar uma flag para SQLite antigo.

## Criterio de encerramento

### Meta solicitada em 28/12: quarta-feira, 30/12/2026

A ativacao V1 foi confirmada em producao e nao deve voltar para a fila de ensaios.
O trabalho passa ao V2. A ordem de fechamento e: V2 (quatro bancos, escopo,
health/publicacao e consumidores); SofIA (requisicoes/resultados/cursores, nonces
e auditoria); manutencao AD (diario/outbox/entregas); controles/manifests restantes
da Revisao de Acessos e diagnosticos privados de replicacao; configuracoes e
demais persistencias operacionais classificadas. Fechar com auditoria ampliada,
aceite dos fluxos e backup/restauracao do conjunto final. O teste real da Revisao
de Acessos continua atribuido ao Jr; nao repetir sua carga para aguardar esse teste.

Essa data e uma meta de execucao, nao evidencia de conclusao. A lista so diminui
quando o retorno do Rigel confirma o corte e os leitores/escritores. Configuracoes,
manifests e artefatos nao desaparecem do escopo por nao serem um SQLite. Excel SLA
e segredos DPAPI continuam sendo as duas excecoes autorizadas. O auditor de 16
fronteiras ainda precisa ser ampliado aos cortes adicionais antes do encerramento.

O primeiro pacote V2 agrupa schema, deployment e ensaio de transporte por streaming
num comando. Nao reconta milhoes de linhas na origem ativa nem importa seu historico
para testar tipos. Contratos e comando estao em
[SENTINEL_POSTGRESQL_ALERTAD_V2.md](SENTINEL_POSTGRESQL_ALERTAD_V2.md).

O modelo V2 foi confirmado no Rigel: 29 tabelas/135 colunas, transporte streaming
revertido e isolado vazio `sentinel_alertad_v2_model_20261228_104901_436`. Nao
repetir esse ensaio. O proximo pacote ensaia o nucleo de captura/checkpoint/filas
somente numa nova copia sintetica; nao e runtime completo nem ativacao. A conta
Windows do worker V2 difere da web e seu acesso SQL deve ser validado antes do
corte, preservando os acessos AD atuais.

O nucleo V2 foi confirmado em `sentinel_alertad_v2_core_20261228_150253_044`,
inclusive disputa entre conexoes e lote de 500 eventos em 1,551 s. Nao repetir.
O proximo pacote ensaia recuperacao e retencao com progresso SQL em outra copia
sintetica; ainda nao seleciona backend, efeitos/diretorio/mailbox ou runtime de
producao. Manter a medida sintetica separada do aceite de desempenho real.

Recuperacao e retencao foram confirmadas em
`sentinel_alertad_v2_recovery_20261228_155242_512`, com retomada de cursor,
recibo incerto, lacunas/geracoes e preservacao de pendencias. Nao repetir.
O pacote seguinte ensaia os efeitos integrados com as mesmas regras do SDK e
comparacao das 12 tabelas contra referencia sintetica, em nova copia do modelo
vazio. Ainda nao seleciona SQL para V2 nem migra seus leitores/worker.

A fonte de firmware no Rigel foi conferida: dez agendamentos encerrados e dez
tentativas, sem rascunhos, jobs ativos ou blobs de senha retidos naquele snapshot.
A preparacao de 051 e a simulacao correspondente estao em
[SENTINEL_POSTGRESQL_AGENDAMENTOS_FIRMWARE.md](SENTINEL_POSTGRESQL_AGENDAMENTOS_FIRMWARE.md).
O backend foi trocado em 18/12/2026: SQL exclusivo, sem fallback SQLite;
10 referencias DPAPI, comparacao integral, HTTP 200 e worker com resultado 0.
Backup/preparacao: `switch-jobs-cutover-20261218_101159_490`.
A listagem exibiu os 10 registros. Detalhes e abertura dos logs nao foram
confirmados visualmente; nao interpretar a screenshot da lista como esses testes.

So afirmar persistencia integral quando toda fronteira operacional levantada
tiver seu destino e seus fluxos ativos conferidos no Rigel, com as duas excecoes
autorizadas. Manter testes de regressao e verificacao de backup/restauracao.
Nenhum conjunto finito de testes garante ausencia absoluta de defeitos; cada
resultado deve dizer exatamente quais comportamentos foram conferidos.
