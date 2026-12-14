# Baseline aprovada de administradores: escrita SQL

## Situacao

Preparacao inativa. O repositorio nao esta ligado as telas, ao leitor SQL ou
ao worker de espelho. Nao aplicar a SQL 041 nem retirar o JSON nesta etapa.
Nao ha flags de ativacao, carga automatica ou modificacao da baseline real.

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

## Integracao Pendente

Antes de ativar: integrar as tres acoes de aprovacao com revisao isolada,
preservar autorizacao e escopo, adaptar leitores/capturas do Monitor de Admins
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
Nao comprovam aplicacao real da 041 nem CRUD SQL pelo navegador.
