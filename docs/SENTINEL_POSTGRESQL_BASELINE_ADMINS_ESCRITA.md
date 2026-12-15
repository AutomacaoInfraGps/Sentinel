# Baseline aprovada de administradores: escrita SQL

## Situacao

Integracao opt-in preparada nas leituras e nas tres acoes web da baseline,
sem ativacao. Capturas e publicadores do espelho integram a revisao SQL.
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

Capturas do publicador agora selecionam a baseline pela fronteira de storage.
Em SQL, nao abrem o arquivo legado e conferem revisao e conteudo antes de
aceitar a captura. A revisao participa do digest mesmo quando o documento
volta ao mesmo conteudo; recibos antigos nao autorizam publicar outra revisao.
Falha SQL ou flags parciais nao provocam fallback para o arquivo local.

Inicializacao e edicao da autoridade usam o mesmo advisory lock transacional
dos publicadores antigos. Bootstrap e sincronizador legados verificam a
existencia da autoridade depois desse lock e antes de travar/gravar tabelas.
Tabela 041 ausente ou vazia mantem o caminho legado; linha primaria presente
bloqueia publicacao legada mesmo se os arquivos opt-in forem removidos.
Essas consultas nao leem contas e nao exigem aplicar 041 nesta etapa.

Capturas primarias agora podem ser publicadas somente se revisao, documento,
contas projetadas e dispositivos com baseline ainda concordarem com a
autoridade, dentro do mesmo advisory lock. Bootstrap com JSON continua
bloqueado. Nenhum publicador grava ou cria aprovacoes na autoridade.

`admin_baseline_projection.py` grava a projecao normalizada na mesma transacao
da inicializacao/edicao primaria e confere contas, chaves de dispositivos e
hash da baseline antes do commit. Leitura primaria tambem exige equivalencia.
Fonte normalizada ausente bloqueia inicializacao. Dispositivos novos recebem
apenas identidade declarada, sem inferir regional, inventario ou coleta.
Listas vazias preservam a chave; contas removidas e dispositivos somente na
baseline ficam historicos, sem DELETE. Metadados/evidencia dos dispositivos
existentes nao sao substituidos por uma aprovacao.

Alteracao primaria invalida o digest do marcador anterior, sem atualizar seus
horarios. O proximo ciclo captura/confronta a revisao atual e so entao publica
um marcador novo. Observacoes, divergencias declaradas e horarios de coleta
nao sao alterados pela edicao. A publicacao continua preservando consultas
parciais, ausencia de evidencia e regras de confirmacao existentes.

Antes de ativar: concluir a conferencia dos demais consumidores do Monitor de
Admins e preparar o ensaio/carga/ativacao. Baseline global vazia e valida quando
confirmada pela autoridade SQL, sem preenchimento a partir de observacoes.
O caminho legado continua recusando arquivo global vazio ou ausente.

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
`admin_baseline_publishers_test.py` confere capturas revisionadas sem JSON,
mudancas durante captura, recibos obsoletos e bloqueio dos dois publicadores
antes de qualquer escrita. Tudo usa arquivos temporarios e SQL sintetico.
