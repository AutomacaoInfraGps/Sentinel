# Relatorio De Certificados: Persistencia SQL

## Situacao

Integracao opt-in preparada e inativa. Nao aplicar 042, criar flags, retirar JSON
ou reiniciar web nesta etapa. Sem flags, coletor e telas mantem JSON legado.

O coletor `coleta_dados_acraby.py` obtem credenciais no cofre, consulta WinRM,
normaliza metadados e substitui atomicamente `certificate_disk_report_acrab.json`.
Falhas de credencial/remoto/formato/publicacao nao devem apagar o ultimo
relatorio. Retorno remoto `None` nao equivale a lista vazia `[]` confirmada.
A tela e a atualizacao manual leem esse arquivo; o leitor SQL opcional atual
somente confere o espelho legado, nao e uma autoridade de escrita.

## Repositorio Preparado

`certificate_report_repository.py` preserva objeto unico ou lista, ordem dos
registros, aliases, maiusculas, Unicode, valores ausentes/nulos e datas textuais.
Registros duplicados nao sao fundidos. Data invalida ou sem fuso nao vira data
real de vencimento: a classificacao temporal permanece responsabilidade da tela.
Nao afirma unicidade por thumbprint, host/regional ou confianca criptografica.

Aceita somente aliases de thumbprint, subject, issuer e notAfter. Campo extra,
valor nao textual/nulo, alias conflitante, NUL ou documento acima de 8 MB bloqueia
gravacao, sem descartar silenciosamente dados. PFX, PEM, chave privada, segredo,
credencial e referencias de acesso nunca sao campos aceitos no relatorio.
Lista vazia e valida quando explicitamente publicada; autoridade ausente e erro.

Inicializacao unica e substituicao por revisao esperada usam uma transacao.
Uma coleta concorrente com revisao antiga nao sobrescreve o relatorio atual.
Falha de commit/retorno SQL divergente nao confirma publicacao; nao ha retry
automatico. Datas SQL de criacao/atualizacao sao datas de persistencia, nao
datas de coleta, validade ou prova da origem dos registros legados.

`042_certificate_report_repository.sql` prepara tabela privada separada do
espelho legado 021, sem modificar tabelas existentes. Coletor recebe SELECT,
INSERT e UPDATE apenas das colunas operacionais, sem DELETE. PUBLIC,
sentinel_reader e sentinel_api nao recebem acesso. SQL exige instancia/porta/
diretorio de dados previstos; banco isolado tem nome validado proprio.
Conexao padrao usa o segredo PostgreSQL existente, somente Rigel/producao.

## Simulacao

`audit_certificate_report_source.py` sem argumentos le somente o relatorio
local, valida metadados e confere que os bytes nao mudaram durante a leitura.
Mostra contagens, formato e digest canonico, sem assuntos, thumbprints, nomes,
caminhos ou credenciais. Nao acessa SQL/cofre/WinRM nem grava arquivos.
`--source ARQUIVO` permite copia explicita; `--allow-empty` aceita lista vazia
revisada. Arquivo ausente/invalido nunca equivale a ausencia de certificados.
Chaves JSON duplicadas sao recusadas. Digest preserva ordem da lista e aliases.

## Integracao Opt-In Preparada

`certificate_report_storage.py` exige os dois arquivos de configuracao:

- `instance/certificate-report-storage.json`: `{"backend":"postgresql"}`.
- `instance/certificate-report-sql-only.json`: `{"version":1}`.

Nao criar esses arquivos ainda. Ausencia completa mantem o modo legado;
flags parciais, duplicadas/invalidas e perfis fora de Rigel/producao bloqueiam
operacao, sem fallback. SQL exige caminho canonico do relatorio. Nao cria
tabela, inicializa autoridade, busca segredos de equipamentos ou executa coleta.

Coletor captura revisao antes de ler credenciais e antes do WinRM. Um token
permite uma unica tentativa de publicacao; mudanca de backend ou caminho
recusa a gravacao. Resultado remoto `None`, formato invalido, erro remoto ou
credencial ausente nao publica nada. Lista vazia explicitamente retornada e
publicada. Falha/conflito SQL nao salva JSON nem informa sucesso. Modo legado
mantem publicacao por arquivo temporario e substituicao atomica, com limpeza.

Tela e resposta de refresh usam SQL antes de consultar existencia do arquivo.
SQL indisponivel ou autoridade ausente mostra estado indisponivel, nao ausencia
confirmada de certificados. Nao preenche dados com JSON local. Horario exibido
em SQL e de persistencia (`atualizado_em`), lido no mesmo snapshot do documento;
nao e horario de coleta. A classificacao temporal existente permanece identica:
vencimentos sem fuso/invalidos continuam desconhecidos.

O leitor opcional do espelho e desabilitado quando SQL primario e selecionado
ou sua configuracao e invalida; nem chamadas diretas de fetch abrem JSON nesse
estado. Login e controle de operador da acao de refresh permanecem intactos.
Nenhuma conta real, segredo DPAPI ou permissao de equipamento e alterada.

## Proximos Passos

Depois do ensaio isolado aprovado, usar o corte controlado descrito abaixo.
Nao ativar apenas por ter publicado estes scripts ou aplicado DDL em banco temporario.
Nao tratar mtime legado como horario de coleta ou inferir origem do relatorio
antigo a partir da configuracao atual do coletor.

## Conferencia E Carga Preparadas

`migrate_certificate_report.py` sem argumentos mantem a simulacao anterior,
mesmo digest canonico, sem conexao SQL. Nao altera backend nem aplica DDL.
SQL exige Rigel/producao; a conexao usa o segredo PostgreSQL ja existente.
Resultados SQL nao afirmam ausencia de acesso ao cofre PostgreSQL, mas nao
acessam chaves privadas nem credenciais de equipamentos.

- `--check-database`: le somente a autoridade SQL, sem abrir o JSON. Autoridade
  ausente nao e relatorio vazio confirmado. Saida contem contagens e revisao.
- `--check-database --verify-source`: compara o documento inteiro, incluindo
  envelope, aliases, valores e ordem, contra a origem ou `--source COPIA`.
- `--rehearse-db BANCO --source COPIA --expected-digest DIGEST`: aceita somente
  banco isolado com nome validado, coletor/porta previstos e autocommit false.
  Conexoes SEMPRE encerram com rollback e close. Exige autoridade inicialmente
  vazia, compara o espelho legado 021 antes/depois privadamente e confirma que
  a autoridade segue vazia. Nao exporta hashes dos conteudos do espelho.
- `--apply --expected-digest DIGEST --writers-stopped --runtime-account-confirmed`:
  reservado ao script de corte, nao executar manualmente. Exige web parada, caminho
  canonico, backend legado e origem inalterada ate o commit. Inicializacao unica;
  falha nao autoriza repetir carga. Nao modifica o espelho legado.

`--allow-empty` e explicito; ausencia/erro de arquivo nao vira lista vazia.
`rehearse_certificate_report.ps1 -ExpectedDigest DIGEST` faz copia restrita,
confere digest, cria dump, restaura com proprietarios e grants em banco novo
restrito e aplica 042 SOMENTE nesse banco. Executa a carga revertida e conserva
banco/backup para conferencia. Nao para web/escritores, nao cria flags, nao altera
roles globais nem consulta equipamentos. Exige mesma conta Windows da tarefa.
Se 042 ja existir em producao, interrompe para conferencia sem repetir DDL.
`-SomentePlano` nao exige Rigel, senha nem dependencias PostgreSQL.

## Auditoria Primaria

O worker existente em `certificate_reader.py` troca a verificacao do espelho
por leitura SQL primaria quando configurado. Publica no mesmo arquivo de status
modo `persistencia_sql_preparada`, contagem de registros, revisao e horario de
persistencia, sem JSON operacional, coleta ou novo worker. Nao conta como leitura
de usuario, nao prova uso da tela e nao afirma origem ou confianca criptografica.
Erro SQL/autoridade ausente publica indisponivel; lista vazia inicializada e pronta.

`audit_certificate_reader.py` seleciona o modo primario automaticamente.
Sem argumentos, le apenas configuracao/status; `--check-database` confere SQL
explicitamente, sem depender da existencia do JSON. `audit_readers.py` reconhece
esse status no dominio `certificados_legados` por compatibilidade: continuam 17
dominios, sem somar o antigo espelho com a autoridade nova. Telemetria vencida,
status legado ou dados invalidos nao comprovam prontidao primaria.
O consolidado padrao continua sem consultar SQL. Estas conferencias nao substituem
testes de coleta ou confirmacao visual apos o corte.

## Ativacao Controlada

`activate_certificate_report.ps1 -ExpectedDigest DIGEST -EnsaioDirectory PASTA`
exige Rigel/producao, PowerShell elevado na mesma conta Windows da tarefa web,
ensaio aprovado e confirmacao de que os demais escritores estao pausados.
As senhas solicitadas pelo PostgreSQL sao da conta existente `sentinel_admin`,
nao de equipamentos nem da chave recuperavel de VMs.

O script confere a copia ensaiada e a origem atual, cria pasta restrita nova
`certificate-report-cutover-DATA_HORA_MS`, congela o documento e produz dump novo.
Confere o catalogo do dump; isso nao equivale a restaurar esse backup novo.
Aplica 042 em producao somente se ausente. Desabilita a tarefa, para a web,
confere a parada real e os bytes congelados antes de consultar o destino SQL.
Inicializa somente autoridade vazia e confere revisao 1, digest e documento inteiro.
O espelho legado nao e alterado pelo corte.

Somente apos a conferencia cria as duas flags com CreateNew, verifica o backend,
move o JSON original para a pasta restrita e aplica ACL explicita no arquivo.
Reativa a tarefa, aguarda HTTP 200 e confere a autoridade SQL sem ler JSON.
Nao executa coleta, nao acessa chaves privadas e nao testa equipamentos.
Nao cria usuarios, senhas ou chaves. Os arquivos preservados sao backups
restritos, nao fallback operacional. Nao remove outros arquivos nem dominios.

Em falha, enviar etapa e retorno sanitizado. Nao repetir a ativacao inicial.
Depois de qualquer tentativa de carga, nao reativa escritores legados
automaticamente. Flags parciais e JSON ja retirado podem ser retomados com
`-Retomar -BackupDirectory PASTA_DO_CORTE -ExpectedDigest DIGEST` apos conferencia:
contexto, copia e SQL precisam conferir; uma carga existente nao e repetida.
Revisao diferente de 1 durante a retomada exige analise, nao sobrescrita.
Falha de HTTP depois da selecao SQL nao restaura JSON nem remove flags.

`-SomentePlano` nao consulta banco, tarefas ou arquivos operacionais.
Depois do corte, conferir a tela; coleta real continua sendo uma acao separada,
com autorizacao existente. HTTP 200 e autoridade validada nao comprovam coleta,
origem dos certificados ou confianca criptografica.

## Cobertura

Testes sinteticos cobrem contrato SQL, revisoes, rollback, listas vazias,
aliases/nulos/datas, escopo de campos, privacidade e simulacao sem efeitos.
Nao consultam equipamentos, nao aplicam 042 e nao comprovam coleta real,
restauracao PostgreSQL ou CRUD pelo navegador.
Testes de storage/consumidores exercitam coletor real com WinRM/cofre falsos e
funcoes web isoladas por AST: concorrencia, commit falho, retorno vazio/ausente,
falha remota, autorizacao existente, flags alteradas e nenhum fallback para JSON.
Testes de migracao cobrem confirmacoes, rollback, destino isolado e preservacao
do espelho. Testes de auditoria primaria verificam status sem identidades,
configuracao invalida, erro SQL e contagem zero confirmada. O PowerShell tem testes
de parser/plano/guardas e do fluxo de ativacao real com fronteiras substituidas
por fakes: backup novo, carga unica, retomada, flags parciais, origem alterada,
falhas de commit/parada/HTTP e retirada com ACL. Nao executam PostgreSQL,
equipamentos ou tarefas reais.
