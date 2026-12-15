# Baseline aprovada de administradores: escrita SQL

## Situacao

Integracao opt-in preparada nas leituras e nas tres acoes web da baseline,
sem ativacao. Capturas e publicadores do espelho ainda precisam de adaptacao.
Nao aplicar a SQL 041, criar flags ou retirar o JSON nesta etapa.
Nao ha carga automatica ou modificacao da baseline real.

A fonte atual e o arquivo definido em `fortianalyzer.admin_baseline_file`,
relativo ao projeto quando nao absoluto, com padrao `admin_baseline.json`.
`web_config.py` carrega esse documento e o grava nas acoes explicitas de
aprovar, remover da baseline e definir baseline de um dispositivo.
As observacoes dos equipamentos sao uma fonte diferente, nao aprovacao.

## Repositorio Preparado

`services/admin_baseline_repository.py` oferece leitura consistente,
inicializacao unica e gravacao com revisao esperada. Chaves de dispositivos,
nomes de contas, maiusculas, Unicode e ordem das listas sao preservados.
Contas com o mesmo nome em dispositivos diferentes nao sao fundidas.
Listas vazias sao validas e distintas de ausencia de autoridade SQL.
Duplicatas exatas, espacos externos, estruturas invalidas e documentos
acima do limite sao recusados, nao corrigidos silenciosamente.

Atualizacao desatualizada e recusada. Retorno SQL divergente ou falha de commit
nao confirma gravacao. Erros nao mostram nomes de dispositivos ou contas.
O repositorio nao abre JSON, cache observado, cofre ou API de equipamentos;
a conexao padrao usa a credencial PostgreSQL existente no Rigel/producao.

`041_admin_baseline_repository.sql` prepara a tabela privada
`operacional.admin_baseline_runtime`, com documento, versao e revisao.
Nao altera `baseline_admins_aprovada`, `contas_admins_observadas`, divergencias
ou tabelas de dispositivos. Coletor recebe SELECT, INSERT e UPDATE das colunas
operacionais, sem DELETE. PUBLIC, sentinel_reader e sentinel_api nao recebem
leitura. Isso nao revoga privilegios administrativos ou outros grants herdados.

A validacao Python nao impede escrita SQL direta por um papel privilegiado.
O repositorio nao autentica quem aprovou, nao autoriza escopo regional e nao
cria historico de decisoes. Horario de gravacao nao e prova de aprovacao humana.
Essas responsabilidades precisam permanecer nos controles da aplicacao.

## Simulacao da Fonte

`scripts/database/audit_admin_baseline_source.py` sem argumentos resolve somente
a fonte configurada, sem resolver credenciais do environment. Le esse arquivo,
valida o formato e mostra apenas contagens e digest, sem nomes ou caminhos.
Nao le observacoes, nao infere vinculos com inventario, nao acessa SQL ou cofre
e nao grava nada. Arquivo ausente/invalido nao equivale a baseline vazia.

`--source ARQUIVO` permite uma copia explicita, sem abrir environment.
Documento global vazio exige `--allow-empty` explicito; listas vazias de um
dispositivo sao preservadas. Chaves JSON duplicadas sao rejeitadas.
O digest mantem a ordem das listas e nao representa validacao de identidades,
permissoes ou estado dos equipamentos. Contagens nao sao pessoas unicas.

## Integracao Opt-In Preparada

`services/admin_baseline_storage.py` seleciona SQL somente com os dois arquivos:

- `instance/admin-baseline-storage.json`: `{"backend":"postgresql"}`.
- `instance/admin-baseline-sql-only.json`: `{"version":1}`.

Nao criar esses arquivos ainda. Sem ambos presentes, so a ausencia completa
mantem o comportamento legado. Flags parciais, duplicadas, invalidas ou perfil
fora de Rigel/producao sao recusados. O documento lido carrega revisao e origem
isoladas por chamada, sem estado compartilhado ou cache global de aprovacoes.
Cada documento permite uma tentativa de gravacao; falha exige nova leitura.

`_load_admin_baseline` le a autoridade antes de testar a existencia do JSON.
`_save_admin_baseline` exige um documento SQL revisionado quando selecionado.
Mudanca de backend ou de caminho configurado entre leitura e gravacao bloqueia
a escrita, sem salvar o documento no JSON como fallback. A origem usa o mesmo
resolvedor da simulacao, sem resolver segredos do environment.

As rotas existentes continuam adicionando/removendo contas somente do
dispositivo solicitado. A definicao explicita mantem sua ordenacao/deduplicacao
ja existente; a carga do repositorio nao normaliza as listas por conta propria.
Sucesso e invalidacao de cache ocorrem depois de confirmar a gravacao. Conflitos
retornam 409, dados invalidos 400 e indisponibilidade 503, sem nomes ou mensagens
do driver. Login e verificacao de operador existentes permanecem exigidos.
Nenhuma lista observada e usada como preenchimento automatico da baseline.

## Integracao Pendente

Antes de ativar: adaptar os demais leitores/capturas do Monitor de Admins
e bloquear publicadores antigos que possam recuar a projecao de aprovacoes.
Conferir o documento primario e a projecao normalizada na mesma transacao,
sem recalcular observacoes antigas como se fossem coletas novas.
Preservar regras de visibilidade parcial, manutencao e duas coletas validas.

Depois da integracao: planejar carga conferida, ensaio isolado e ativacao
controlada. Nao ativar apenas porque a tabela foi criada. O compartilhamento
da planilha de contatos com o projeto SLA permanece fora desta mudanca.

## Testes

`admin_baseline_repository_test.py` usa SQL sintetico para validar isolamento,
revisoes concorrentes, rollback, dados invalidos, privacidade e schema.
`admin_baseline_source_audit_test.py` usa arquivos temporarios e confirma
contagens, configuracao, erros sanitizados e ausencia de acesso SQL/cofre.
`admin_baseline_storage_test.py` exercita rotas reais isoladas da aplicacao com
SQL sintetico: concorrencia, falha de commit, dados invalidos, autorizacao de
operador, flags/caminho alterados e ausencia de fallback para JSON.
Nao comprovam aplicacao real da 041 nem CRUD SQL pelo navegador.
