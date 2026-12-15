# Relatorio De Replicacao AD

## Escopo

Preparacao inativa para substituir a persistencia JSON do relatorio por SQL.
Nao altera web, coletor, scripts PowerShell, tarefas, AD, permissoes de usuarios
ou o espelho normalizado existente em 019/020. Nao executar 043 manualmente.

Conferencia enviada pelo operador em 15/12/2026:

- Local: 34 linhas, 31 nomes completos distintos, 3 linhas Origem e 31 Destino;
  tres erros operacionais, com totais declarados 31 saudaveis e 3 problemas.
- Publica: 31 linhas, os mesmos 31 nomes completos, envelope legado diferente;
  tres erros operacionais, mesmo com total declarado de zero erros de replicacao.
- A regra atual da tela prefere o maior total declarado, com empate local.
  Portanto, a selecao prevista e local; nao e uma selecao pela data mais nova.

Essas contagens nao comprovam saude real do AD nem autorizam fundir linhas.
Status OK em uma linha nao apaga os erros operacionais. Datas locais sem fuso
sao preservadas como texto, sem conversao ou criacao de horarios de coleta.

## Autoridade Preparada

`services/replication_report_repository.py` guarda um documento com duas chaves:
`local` e `publica`, mantendo cada envelope, linhas, ordem, nulos, campos ausentes,
contadores textuais e erros originais. Uma fonte ausente e representada por null;
isso nao significa que uma falha de leitura ou JSON null seja ausencia confirmada.
As duas fontes ausentes nao podem inicializar autoridade. Lista explicitamente
vazia e valida; arquivo ilegivel nao e convertido para uma lista vazia.

Campos aceitos sao metadados do relatorio conhecidos na auditoria existente.
Campos desconhecidos, credenciais estruturadas, valores incompatíveis, NUL,
Unicode invalido, contadores negativos/booleanos e documentos maiores que 8 MB
sao rejeitados, nao descartados. Textos livres de erros/detalhes sao preservados
como conteudo restrito e nao exportados pelo diagnostico. Isso nao e um detector
de segredos eventualmente incluidos pelo coletor em texto livre.

`043_replication_report_repository.sql` prepara uma tabela privada de autoridade,
sem modificar o espelho 019/020. Apenas o coletor recebe SELECT, INSERT e UPDATE
nas colunas de publicacao. Nenhuma role ou senha e criada; nenhum DELETE e concedido.
O script exige banco/porta/diretorio previstos, ou banco isolado com nome especifico.

Repositorio usa identidade SQL conferida, timeouts e transacoes. Inicializacao
unica; atualizacoes exigem revisao esperada. Erro de commit nao retorna sucesso.
Conflito nao e repetido automaticamente. Callback pode verificar a origem antes
do commit de inicializacao. Leitura publicada retorna instante de persistencia
com fuso no mesmo snapshot, nao instante de coleta. Nao abre arquivos nem acessa AD.

## Simulacao Sem Gravacao

No Rigel, executar `scripts/database/audit_replication_report_source.py`.
Pode receber `--source` e `--public-source` com caminhos explicitos. A origem
publica segue as regras de ambiente existentes, sem importar config ou aplicativo.
Se o servico usa ambiente diferente do terminal, informar seu caminho exato;
o comando nao descobre o ambiente de outro processo.

A simulacao le ambas as fontes, aceita UTF-8/BOM ou Latin-1, rejeita chaves JSON
duplicadas e confere novamente os bytes de ambas. Erro/permissao invalida tudo,
sem eleger silenciosamente a outra origem. A leitura dos arquivos e sequencial,
nao atomica; a carga futura exigira pausa dos escritores e copias congeladas.
Digest canonico considera documentos, presenca, tipos e ordem das listas;
nao considera formatacao JSON ou caminhos. Nao exporta nomes, textos de erros,
IP, credenciais ou documentos integrais. Nao acessa SQL, cofre ou equipamentos.

## Etapas Restantes

Depois de conferir a simulacao, integrar publicadores e consumidores ao backend
opt-in, incluindo a origem publica e os fluxos do consolidado. A selecao de fonte
e normalizacao de apresentacao atuais nao devem ser alteradas pela persistencia.
Validar contratos com dados sinteticos, preparar carga/ensaio com rollback e
corte retomavel com backup. So entao retirar JSON do caminho operacional.
Publicacao destes arquivos nao ativa backend nem conclui a migracao da replicacao.

Testes locais exercitam repositorio com SQL simulado, commit/rollback, conflito,
privacidade, envelopes, erros, ordem, datas e simulacao CLI sem efeitos.
Nao comprovam execucao de DDL, restauracao, coleta real ou funcionamento no navegador.
