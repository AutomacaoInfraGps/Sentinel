# Relatorio De Certificados: Persistencia SQL

## Situacao

Repositorio preparado e inativo. Nao aplicar 042, criar flags, retirar JSON
ou reiniciar web nesta etapa. Coletor e telas nao foram alterados.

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

## Proximos Passos

Integrar coletor e tela ao storage opt-in, capturando revisao ANTES da coleta.
Preservar falhas e publicacao vazia confirmada, bloqueio de concorrencia,
datas de atualizacao e classificacao temporal existente. Adaptar auditorias e
leitor do espelho para reconhecer autoridade primaria sem ler JSON operacional.
Depois preparar carga/ensaio/ativacao com backup e retirada controlada do arquivo.
Nao tratar mtime legado como horario de coleta ou inferir origem do relatorio
antigo a partir da configuracao atual do coletor.

## Cobertura

Testes sinteticos cobrem contrato SQL, revisoes, rollback, listas vazias,
aliases/nulos/datas, escopo de campos, privacidade e simulacao sem efeitos.
Nao consultam equipamentos, nao aplicam 042 e nao comprovam coleta real,
restauracao PostgreSQL ou CRUD pelo navegador.
