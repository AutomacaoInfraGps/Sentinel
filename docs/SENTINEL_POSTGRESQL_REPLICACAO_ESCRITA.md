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

Depois de conferir a simulacao, integrar telemetria primaria, carga/ensaio e
ativacao controlada. Ainda NAO selecionar SQL, criar flags ou retirar arquivos.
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
nesse modo, inclusive em chamada direta de fetch; status primario ainda precisa
ser integrado ao worker/consolidado antes da ativacao.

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
nao muda periodicidade e nao acessa outras bases. Telemetria primaria e ensaio
isolado ainda precisam ser preparados antes do corte.

Testes PowerShell fazem parsing sem executar os scripts; os testes de fluxo
executam os corpos reais com repadmin, Python/SQL e escrita substituidos por
fakes locais. Cobrem ordem preflight/coleta/publicacao, modo legado, erro de
coleta, nenhuma linha e commit falho. Nenhum teste usa AD, banco ou tarefa reais.
