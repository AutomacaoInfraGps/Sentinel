# Relatorio De Replicacao AD

## Escopo

Preparacao opt-in para substituir a persistencia JSON do relatorio por SQL.
Sem flags, web e scripts continuam usando o backend legado. Nao altera tarefas,
AD ou permissoes de usuarios. Nao executar 043 manualmente.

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

Depois do ensaio isolado aprovado, usar a ativacao controlada descrita abaixo.
Nao selecionar SQL, criar flags ou retirar arquivos manualmente.
A selecao de fonte
e normalizacao de apresentacao atuais nao devem ser alteradas pela persistencia.
Preparar carga/ensaio com rollback e corte retomavel com backup.
Publicacao destes arquivos nao ativa backend nem conclui a migracao da replicacao.

Testes locais exercitam repositorio com SQL simulado, commit/rollback, conflito,
privacidade, envelopes, erros, ordem, datas e simulacao CLI sem efeitos.
Nao comprovam execucao de DDL, restauracao, coleta real ou funcionamento no navegador.

## Fronteira Web Preparada

`replication_report_storage.py` exige as duas flags exatas (ainda nao criar):
`instance/replication-report-storage.json` com `{"backend":"postgresql"}` e
`instance/replication-report-sql-only.json` com `{"version":1}`.
Configuracao parcial, duplicada, invalida ou fora de Rigel/producao falha fechada.
Sem ambas, nenhuma conexao SQL e aberta pela fronteira.

A tela `/replicacao` le as duas fontes no mesmo snapshot SQL, aplica a regra
existente e usa a apresentacao atual sem normalizar ou inferir identidades.
Falha SQL retorna 503 e aviso de indisponibilidade, sem ler JSON nem exibir
ausencia de falhas como confirmada. O leitor opcional do espelho e desabilitado
nesse modo, inclusive em chamada direta de fetch. O worker existente publica
status primario, descrito abaixo, sem criar outro worker.

O refresh direto captura a revisao ANTES de executar a coleta. Publica local e
publica juntas em um commit, como o fluxo web anteriormente publicava o mesmo
resultado nos dois arquivos. Atualizacao de apenas uma origem preserva a outra.
Conflito/commit falho nao grava JSON nem informa sucesso. Token consumido nao
pode ser reutilizado e mudanca de backend ou caminho publico bloqueia publicacao.
Ausencia da autoridade bloqueia a coleta antes de consultar AD.

Modo legado mantem JSON local obrigatorio e copia publica best effort em erro
de sistema de arquivos. As substituicoes usam arquivo temporario e os.replace;
falha de substituicao limpa o temporario e preserva o documento anterior.
Isso nao torna as duas gravacoes legadas atomicas entre si.

No modo SQL, o fallback PowerShell que produz arquivo Desktop nao e executado
se a coleta direta estiver indisponivel. A API antiga `/api/replicacao/executar`
recusa esse coletor legado e orienta usar a atualizacao direta. Os controles
globais de operador e CSRF existentes nao foram removidos.

No modo SQL, o resumo publico usa a mesma selecao da tela, somente com totais,
contagem de erros e horario textual; nao retorna nomes nem erros brutos. Nao le
o terceiro caminho legado USERPROFILE/Public/replicacao.json. Indisponibilidade
retorna 503 com contagens null, nao zeros saudaveis. Em modo legado, esse endpoint
mantem seu caminho e contrato anteriores. Totais declarados e erros operacionais
sao mantidos separados; nao representam necessariamente controladores unicos.

O poller do espelho legado para antes de ler arquivos no modo primario ou em
configuracao invalida. Seu escritor tambem verifica backend antes da transacao
e antes do commit. Os dados existentes do espelho nao sao apagados ou convertidos.
Estas guardas nao substituem pausar escritores no futuro corte.

Testes da fronteira e das rotas isoladas por AST usam SQL/coleta falsos: modo
legado, flags invalidas, autoridade ausente, revisao capturada antes da coleta,
concorrencia, falha de commit, resumo agregado, leitura sem JSON e mensagem 503.
O aplicativo web real nao e importado e nenhum equipamento e consultado.

## Scripts E Consolidado Preparados

Os scripts principais da raiz `Replicacao_Servers.ps1` (fonte publica) e
`Replicacao_Final.ps1` (fonte local) usam `ReplicationPublication.ps1`.
Sem flags, nao exigem Python/SQL e mantem as publicacoes legadas.
Com qualquer flag presente, a ponte Python precisa confirmar modo SQL valido,
autoridade e revisao ANTES de executar repadmin. Configuracao parcial nao
autoriza coleta. Para a origem publica, JsonPath deve corresponder ao caminho
configurado; destino customizado divergente e recusado, nao atribuido ao SQL global.
O script local deixa de usar Desktop em modo SQL e publica explicitamente local.

A ponte `publish_replication_report.py` recebe payload e recibo somente por stdin
UTF-8. Recibo contem origem, revisao e hash de vinculo de caminhos, nao nomes,
conteudo do relatorio ou credenciais; fica apenas em memoria. Publicacao relera
a autoridade e exige a revisao capturada antes da coleta, mais CAS no UPDATE.
Replay ou outra publicacao concorrente nao sobrescrevem dados novos. Somente
a origem publicada e substituida; a outra permanece intacta.

No modo SQL, erro de repadmin, ausencia de linhas reconhecidas ou erro de commit
interrompem sem publicar e sem gravar JSON/HTML. Nao se declara inventario vazio
a partir de saida nao interpretada. O parser original nao foi reescrito e nao
ganhou novas inferencias. O script publico nao cria diretorios ou abre navegador
nesse modo. As verificacoes do auxiliar SQL nao substituem conferencia de commit
incerto nem autorizam repeticao automatica.

Versoes antigas em `scripts/Replicacao_Servers.ps1` e `scripts/replicacao/`
(Direto, JSON, Simple e Simples) sao bloqueadas antes de coleta/criacao de pastas
quando qualquer flag existe, e conferem novamente antes de Out-File. Isso inclui
o gerador de dados de teste Simple, que nunca deve publicar na autoridade real.

`replication_report_presentation.py` monta HTML escapado para o consolidado.
Em modo primario, os helpers e montagem principal leem SQL antes de procurar
fragmentos/HTML/JSON; o bloco numerico usa a mesma captura primaria da tabela,
sem reprocessar nomes em erros brutos com regex. Indicadores usam a apresentacao
ja usada na tela (controladores por nome completo), com erros operacionais e
linhas Origem/Destino separados. Nao somar os erros operacionais aos controladores
como se fossem pessoas/controladores distintos. Desconhecido/sem linhas nao e
sucesso. SQL indisponivel mostra aviso e status Indisponivel; zeros graficos sao
placeholders, nao uma contagem de saude confirmada. Artefatos antigos nao sao
lidos nem removidos pelo cleanup de replicacao no modo primario/invalido.

A chamada existente ao script publico durante executar_tudo permanece: agora
esse mesmo coletor publica no SQL quando o backend for ativado. Nao cria tarefa,
nao muda periodicidade e nao acessa outras bases. O ensaio isolado precisa
ser confirmado pelo operador antes de preparar o corte.

Testes PowerShell fazem parsing sem executar os scripts; os testes de fluxo
executam os corpos reais com repadmin, Python/SQL e escrita substituidos por
fakes locais. Cobrem ordem preflight/coleta/publicacao, modo legado, erro de
coleta, nenhuma linha e commit falho. Nenhum teste usa AD, banco ou tarefa reais.

## Telemetria E Ensaio Isolado

O worker de replicacao existente publica `persistencia_sql_preparada` no modo
primario, com revisao, persistencia com fuso e contagem separada de cada fonte.
Fonte ausente e null, lista vazia inicializada e zero. A soma das duas fontes
nao e quantidade de controladores unicos. Erro SQL/configuracao invalida nunca
publica prontidao ou zeros saudaveis. Nao afirma uso da tela nem nova coleta.
O consolidado `audit_readers.py` reconhece o mesmo dominio `replicacao_declarada`;
permanecem 17 dominios. Le apenas status/configuracao, sem SQL, no modo padrao.
`audit_replication_reader.py --check-database` consulta a autoridade explicitamente,
sem abrir JSON operacional nem executar AD/repadmin. Valores livres nao sao exportados.

`migrate_replication_report.py` sem argumentos simula as duas fontes correntes.
`--source COPIA` espera um unico documento congelado com local e publica, nao
um arquivo individual. `--check-database` nao le origens; `--verify-source` junto
dele compara os dois documentos completos, mantendo campos, tipos e ordem.
O CLI nao seleciona backend. --apply e reservado ao script de corte descrito abaixo.

`--rehearse-db BANCO --source COPIA --expected-digest DIGEST` aceita somente
nome de banco isolado aprovado. Conexoes recusam autocommit e SEMPRE terminam
com rollback/close. A autoridade deve estar vazia antes e depois. O ensaio compara
privadamente as tres tabelas do espelho 019 e o marcador 020 antes/depois; seus
conteudos ou hashes nao sao publicados. A carga revertida conserva a revisao 1
apenas dentro da transacao, nao como gravacao persistida no destino.

`rehearse_replication_report.ps1` exige Rigel/producao e mesma conta da tarefa web.
Congela ambas as fontes em documento novo na pasta de backup restrita; nenhuma
permissao e ampliada antes de salvar conteudo sensivel. Leitura sequencial com
conferencia de bytes nao e captura atomica entre escritores.
Com `-ExpectedDigest`, a copia precisa corresponder exatamente ao digest revisado.
Sem esse parametro, mostra a simulacao congelada e exige ENSAIAR antes de backup
ou criacao de banco. Isso evita exigir um digest antigo enquanto a coleta corrente
continua atualizando horarios. A confirmacao nao aprova saude real do AD.

O script cria dump novo, confere catalogo, restaura com proprietarios/grants em
banco restrito, aplica 043 SOMENTE nele e roda a carga revertida. Preserva banco
temporario, dump e copia. Nao para web, nao cria flags, nao altera roles globais,
nao consulta AD e nao aplica 043 em sentinel. -SomentePlano nao tem efeitos.
Erro deve ser conferido, nao repetido automaticamente. A senha solicitada e de
sentinel_admin existente, nao de AD ou da chave recuperavel de VMs.

## Ativacao Retomavel

Ensaio confirmado pelo operador em 15/12/2026: banco isolado
`sentinel_replication_report_rehearsal_20261215_111019_681`, pasta restrita
`replication-report-rehearsal-20261215_111019_681`, digest
`87e761b13b47118c02d12f6396e9e987c9f20f0164fa424b841f5ceb3246de15`.
Rollback e preservacao do espelho confirmados; producao nao ativada pelo ensaio.
A fonte local tinha 34 linhas, total declarado 35 e quatro erros operacionais;
a publica tinha 31 linhas e tres erros. Essas diferencas sao preservadas.

`activate_replication_report.ps1` exige PowerShell elevado na mesma conta Windows
da tarefa web, Rigel/producao, -EnsaioDirectory e -ExpectedDigest do ensaio aprovado.
O digest do ensaio valida a copia aprovada, nao congela a producao no horario antigo.
Antes de ATIVAR SQL, pausar os demais escritores, inclusive executar_tudo e tarefas
independentes de repadmin/PowerShell. O script controla somente a tarefa web conhecida.
Nao confirma automaticamente que outros processos/tarefas foram pausados.

Cria pasta nova restrita `replication-report-cutover-DATA_HORA_MS`, dump novo e
contexto de retomada. Desabilita/paralisa a web e confere a parada real. Congela
os bytes originais dos dois JSONs, um bundle sem alteracao dos documentos e um
manifesto privado com caminhos/digests. Mostra as contagens ATUAIS e exige
CONFIRMAR CARGA. Nao exige repetir ensaio apenas porque os horarios correntes mudaram.
Pode haver novos erros/diferencas, que precisam ser revisados nessa confirmacao.

Manifesto confere caminhos configurados, presenca/ausencia e bytes de ambas as
origens. Arquivo ausente nao pode aparecer antes do commit. Copias nao sao
sobrescritas. A verificacao do bundle tambem exige igualdade integral com as
copias originais. Isso nao e uma captura atomica entre escritores: a pausa e
indispensavel. Alias local/publica para o mesmo arquivo bloqueia o corte.

Aplica 043 em producao somente se ausente. --apply exige diretorio congelado,
digest atual, web parada e confirmacoes de escritores/conta. Confere os originais
antes de inicializar e no callback anterior ao commit; inicializacao unica, sem
atualizar autoridade existente. Nao reinterpreta totais, nomes, secoes ou datas.
Falha de commit e tratada como resultado possivelmente incerto, nunca como sucesso.

Apos commit, confere SQL integralmente contra o bundle e revisao 1. So entao cria
flags com CreateNew, confirma modo SQL, move cada JSON configurado para a pasta
restrita e aplica ACL explicita. Retirada verifica destino absoluto dentro da
pasta aprovada e hash de cada arquivo antes/depois do Move-Item, sem recursao.
Nao apaga HTMLs ou outros arquivos historicos/Desktop; esses caminhos antigos
nao sao lidos como fallback pelos consumidores primarios preparados.
Reativa a web, aguarda HTTP 200 e consulta a autoridade SQL sem ler JSON operacional.
Dump novo tem catalogo conferido, mas nao e automaticamente restaurado neste corte.

Falha: enviar etapa/retorno sanitizado e preservar a pasta. Nao repetir a carga.
Depois de tentativa de carga, nao reativa escritores legados automaticamente.
Antes de carga, solicita reinicio do legado se a web foi parada e nao ha flags.
Retomar somente com -Retomar -BackupDirectory PASTA_DO_CORTE -ExpectedDigest DIGEST_DO_ENSAIO.
Exige contexto, manifesto, originais/retirados e SQL coerentes; carga existente
nao e repetida. Aceita retirada parcial e flags parciais exatas; divergencia ou
revisao maior que 1 exige conferencia, nao sobrescrita. Falha HTTP depois de
selecionar SQL nao remove flags nem restaura JSON automaticamente.
Retomada sem bundle/manifesto completos e bloqueada para analise.

Testes sinteticos cobrem carga unica, revisao, callback com fonte alterada,
commit falho, prova das duas origens, ausencia explicita, retomada, retirada
parcial, flags parciais e falha HTTP. Nao comprovam o corte real nem nova coleta AD.
Depois do corte, conferir navegador e uma coleta autorizada separadamente.
