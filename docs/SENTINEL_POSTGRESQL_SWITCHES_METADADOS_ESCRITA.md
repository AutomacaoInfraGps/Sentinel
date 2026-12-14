# Metadados de switches: repositorio SQL

## Situacao

Integracao opt-in preparada no gerenciador, sem ativacao. Na ausencia dos dois
arquivos de configuracao, o backend atual permanece inalterado. A ativacao
controlada esta preparada no script abaixo; exige ensaio isolado aprovado.
Nao executar DDL, carga ou criacao de flags manualmente como parte desse corte.

## Escopo

- `services/switch_metadata_repository.py`: leitura, inicializacao unica e
  atualizacao transacional de um documento de metadados.
- `scripts/database/sql/040_switch_metadata_repository.sql`: tabela privada
  `operacional.switch_metadata_runtime`, com versao e revisao.
- Campos como modelo, local, origem do modelo e marcacao CORE sao preservados.
  Chaves de hostid, host e chaves antigas permanecem distintas, sem fusao.
- Campos adicionais, listas, datas textuais e valores booleanos sao preservados.
  Estruturas invalidas e nomes conhecidos de campos de segredo ou referencias
  de credenciais sao recusados; isto nao identifica segredos em texto arbitrario.

Inventario Zabbix, status, credenciais, conectividade, firmware e agendamentos
nao sao alterados. O repositorio nao consulta equipamentos nem abre arquivos
ou o cofre. A conexao padrao usa o acesso PostgreSQL ja existente.

## Garantias e Limites

A leitura usa snapshot SQL consistente. A gravacao exige a revisao lida e
incrementa essa revisao na mesma transacao. Uma edicao desatualizada e recusada;
nao existe repeticao automatica que sobrescreva alteracoes concorrentes.
Inicializacao duplicada nao substitui dados existentes. Retorno divergente ou
falha transacional nao sao reportados como sucesso.

Tabela ausente, autoridade nao inicializada e banco indisponivel nao equivalem
a cadastro vazio. Nao existe fallback JSON dentro deste repositorio. Erros
publicos nao incluem valores de registros ou mensagens do driver.

O gerenciador preserva a prioridade do modelo manual sobre o detectado e,
no modo SQL, verifica outros COREs do inventario usando o documento atual, nao
somente as marcas em memoria. Conflitos concorrentes sao recusados pela revisao.
Campos adicionais sao preservados na edicao manual. Modelos em memoria e cache
de status so sao atualizados depois da gravacao dos metadados; o cache de status
continua separado e nao participa da transacao SQL.

O repositorio nao valida vinculos com o inventario nem resolve conflitos antigos
entre aliases. Leituras do inventario API e XLSX aplicam um documento por lote.
Objetos brutos ja carregados nao sao alterados por leituras de exibicao.
`obter_switch`, a leitura regional do gerenciador e o projetor compartilhado de
status reaplicam metadados atuais em copias. Edicao, preflight, listagem,
detalhe regional, notificacoes, mapa, fluxo neural e exportacao usam essa
projecao. O mapa atualiza metadados inclusive durante manutencao, sem trocar o
status protegido. O fallback de alvo no cache de firmware tambem e projetado.

A leitura SQL dos metadados e compartilhada dentro de uma requisicao Flask,
nao entre requisicoes. Uma gravacao confirmada invalida essa leitura local.
Fora de requisicoes, cada chamada le novamente o SQL. Nao ha worker nem novo
cache em disco. A telemetria existente do leitor de status continua medindo
somente a origem das observacoes de status, nao a origem dos metadados.

A migracao restringe o destino e concede ao coletor leitura, insercao e
atualizacao das colunas operacionais, sem DELETE. Validacao Python nao impede
um administrador privilegiado de alterar dados diretamente por SQL.

## Verificacao

`tests/unit/switch_metadata_repository_test.py` usa um modelo transacional
sintetico, sem PostgreSQL, arquivos operacionais ou equipamentos. Cobre
preservacao de dados, revisoes concorrentes, rollback, erros de commit,
validacao de entradas e restricoes declaradas no DDL. Nao substitui um ensaio
posterior no PostgreSQL nem comprova CRUD pelo navegador.

## Integracao Opt-In

`services/switch_metadata_storage.py` exige os dois arquivos:

- `instance/switch-metadata-storage.json`: `{"backend":"postgresql"}`.
- `instance/switch-metadata-sql-only.json`: `{"version":1}`.

Nao criar esses arquivos nesta etapa. Configuracao incompleta ou invalida,
perfil diferente de producao e maquina diferente de RIGEL sao recusados.
No modo SQL, caminhos alternativos de metadados sao recusados. Cada documento
carrega sua propria revisao e permite uma tentativa de gravacao; falha exige
nova leitura, sem repeticao automatica. Mudanca de backend entre leitura e
gravacao nao permite escrever um documento SQL no JSON.

`tests/unit/switch_metadata_storage_test.py` testa o gerenciador real com SQL
sintetico: prioridade manual, CORE entre gerenciadores com memoria desatualizada,
conflitos, falhas de commit, configuracao e ausencia de fallback de metadados.
Nao importa o aplicativo web nem consulta equipamentos.

## Importacao e Conferencia

`scripts/database/migrate_switch_metadata.py` oferece:

- Sem opcoes: simulacao local, sem conexao SQL. Fonte ausente nao equivale a
  documento vazio. Documento vazio exige `--allow-empty` explicitamente.
- `--check-database`: leitura SQL, sem ler o JSON. Distingue tabela ausente,
  autoridade ainda nao inicializada e autoridade inicializada vazia.
- `--check-database --verify-source`: compara o documento integral com a fonte.
  Divergencia bloqueia a conferencia; nenhuma atualizacao e feita.
- `--rehearse-db BANCO_ISOLADO --expected-digest DIGEST`: aceita somente nomes
  `sentinel_switch_metadata_rehearsal_YYYYMMDD_HHMMSS_mmm`. Usa rollback
  obrigatorio, fecha a conexao e confere ausencia de autoridade apos o ensaio.
  A tabela 040 precisa existir previamente nesse banco; o script nao cria banco
  ou estrutura, nem troca automaticamente o destino de producao.
- `--apply --expected-digest DIGEST --writers-stopped --runtime-account-confirmed`:
  carga unica, com origem canonica, contexto RIGEL/producao e verificacao de
  parada web. As confirmacoes nao pausam outros escritores: eles precisam estar
  realmente parados. Mudanca da fonte durante a carga provoca rollback.

Digest e limitado ao documento de metadados validado, nao a credenciais.
Nomes conhecidos de campos sensiveis sao bloqueados, mas texto arbitrario nao
e classificado automaticamente. Revisar a fonte antes de compartilhar a
simulacao. JSON com chaves duplicadas e rejeitado em qualquer nivel.

O script nunca altera flags de backend, nao apaga JSON e nao reinicia a web.
Falha de commit pode ter resultado incerto: conferir SQL antes de repetir.
Para ativacao, utilizar o procedimento controlado abaixo, nao `--apply` avulso.

`tests/unit/switch_metadata_read_paths_test.py` cobre as leituras, protecao de
status e cache por requisicao. `switch_metadata_migration_test.py` cobre
simulacao, entradas invalidas, contexto, digest, parada web, carga unica,
conferencia, mudanca da fonte e fechamento/rollback do ensaio. Sao testes
sinteticos, nao uma afirmacao de ensaio real no PostgreSQL.

## Ensaio Isolado

Apos simular a fonte no Rigel e revisar o digest, executar
`scripts/database/rehearse_switch_metadata.ps1 -ExpectedDigest DIGEST_REVISADO`.
`-SomentePlano` apresenta as etapas sem executar preparacao ou exigir o Rigel.

O script confere instancia, papel administrativo e conta Windows da tarefa web.
Recusa continuar se a tabela de metadados ja existir no banco de producao.
Cria uma pasta com ACL restrita antes de copiar a fonte. O digest da copia
precisa ser exatamente o revisado; divergencia interrompe antes do backup e
da criacao do banco isolado, sem aceitar automaticamente uma nova captura.

O backup atual e restaurado em um banco novo e restrito, preservando
proprietarios e permissoes. A SQL 040 e executada somente nesse banco isolado.
A carga usa o coletor e rollback obrigatorio. Uma conferencia SQL independente
como administrador confirma que a autoridade isolada continua vazia.

Banco isolado, dump e copia restrita permanecem para conferencia. Nao ha
exclusao automatica, parada de web ou escritores, ativacao de backend ou DDL
no banco de producao. A fonte congelada nao comprova equivalencia com edicoes
realizadas depois da captura; a carga definitiva exigira nova conferencia.

`tests/unit/switch_metadata_rehearsal_script_test.py` verifica sintaxe PowerShell,
plano sem efeitos, bloqueio fora do Rigel e contratos de destino, digest, ACL,
restauracao e rollback. Nao comprova execucao real do ensaio no servidor.

Nenhuma carga, chave ou migracao automatica ocorre na inicializacao do gerenciador.

## Ativacao Controlada

`scripts/database/activate_switch_metadata.ps1` exige PowerShell elevado no
Rigel, mesma conta da tarefa web, `-ExpectedDigest` revisado e
`-EnsaioDirectory` apontando para a pasta restrita do ensaio aprovado.
`-SomentePlano` apenas apresenta as etapas. Outros escritores de metadados
precisam ser pausados pelo operador; o script nao descobre todos esses processos.

O dump do ensaio e reutilizado em uma nova pasta restrita de preparacao.
Ele nao representa alteracoes posteriores nos demais modulos: nao restaurar
automaticamente o banco inteiro a partir dele. A copia dos metadados e atual,
com digest igual ao ensaio, e novamente conferida depois da parada da web.

O procedimento aplica a 040 somente se a tabela ainda nao existir, desabilita
a tarefa web, para a web e confirma a parada com a verificacao compartilhada.
Confere o destino SQL antes de tentar carga. Carga existente e comparada
integralmente com a copia; nunca e sobrescrita ou repetida. Destino vazio
confirmado permite inicializacao unica. A revisao inicial precisa ser 1.

Somente apos confirmar o conteudo SQL, seleciona as duas flags e verifica o
backend. Retira o JSON para a pasta restrita, confere hash e ausencia no caminho
operacional, habilita a tarefa e aguarda HTTP 200. A conferencia SQL final nao
le o JSON. HTTP 200 nao comprova CRUD pelo navegador nem vinculos de inventario.

Em falha, preservar o retorno e a pasta de preparacao. Nao repetir normalmente.
`-Retomar -BackupDirectory PASTA_DO_CORTE -ExpectedDigest DIGEST` permite
continuar sem DDL ou novo backup: sempre confere o SQL antes de qualquer carga.
Se o destino estiver vazio, sem flags e com origem intacta, a retomada explicita
pode inicializar; se a carga ja existir, somente confere e continua.
Flags parciais sao aceitas apenas com conteudo exato esperado, sem sobrescrita.
JSON ja retirado e aceito apenas com hash igual a copia congelada.

Depois de uma tentativa de carga, falha ou commit incerto nao reinicia o backend
legado. Falha de healthcheck preserva SQL e JSON retirado, sem fallback
automatico. Uma edicao SQL posterior ao corte pode impedir a retomada por
divergencia com a copia; nesse caso, conferir o backend ativo, nao recarregar.

`tests/unit/switch_metadata_activation_script_test.py` verifica parser,
protecao de contexto, plano sem efeitos e fluxos de retomada com fronteiras
simuladas (SQL, servico, tarefa e HTTP). Usa apenas arquivos temporarios para
testar flags e retirada. Nao executa ativacao real, PostgreSQL ou cofre.

## Auditoria Apos Ativacao

`scripts/database/audit_switch_metadata.py` sem argumentos confere apenas a
configuracao. `--check-database` exige o backend SQL exclusivo e le a autoridade
em transacao somente leitura. Nao importa o aplicativo web, nao abre o JSON
retirado e nao faz gravacoes, coletas ou consultas ao inventario/cofre de switches.
A conexao real usa a credencial PostgreSQL existente, como os demais auditores.

A saida mostra revisao, registros e COREs declarados, sem identidades, modelos,
locais ou hashes de conteudo. Autoridade ausente ou falha de consulta nao e
confundida com cadastro inicializado vazio. `postgresql_acesso_tentado` indica
a tentativa; em falha, `postgresql_acessado: null` nao afirma se houve conexao.
Sem `--check-database`, `estado_sql_confirmado: null` nao comprova prontidao SQL.

`scripts/database/audit_readers.py --check-switch-metadata` inclui essa consulta
em `persistencias_primarias.metadados_switches`, separada dos 17 leitores de
telemetria. O comando retorna sucesso somente quando os leitores estao prontos
e o estado SQL dos metadados foi confirmado. O modo padrao continua sem SQL.
Nao e criado worker nem novo arquivo de telemetria para os metadados.

Revisao maior depois de uma edicao e evidencia de nova gravacao do documento,
nao atribuicao de campo, autor ou prova de interacao HTTP. O teste pelo navegador
continua sendo uma evidencia separada. A consulta nao aprova vinculos com o
inventario nem afirma que toda a persistencia do Sentinel ja foi migrada.
