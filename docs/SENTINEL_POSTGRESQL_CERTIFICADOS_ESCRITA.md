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

Adaptar auditorias e
leitor do espelho para reconhecer autoridade primaria sem ler JSON operacional.
Depois preparar carga/ensaio/ativacao com backup e retirada controlada do arquivo.
Nao tratar mtime legado como horario de coleta ou inferir origem do relatorio
antigo a partir da configuracao atual do coletor.

## Cobertura

Testes sinteticos cobrem contrato SQL, revisoes, rollback, listas vazias,
aliases/nulos/datas, escopo de campos, privacidade e simulacao sem efeitos.
Nao consultam equipamentos, nao aplicam 042 e nao comprovam coleta real,
restauracao PostgreSQL ou CRUD pelo navegador.
Testes de storage/consumidores exercitam coletor real com WinRM/cofre falsos e
funcoes web isoladas por AST: concorrencia, commit falho, retorno vazio/ausente,
falha remota, autorizacao existente, flags alteradas e nenhum fallback para JSON.
