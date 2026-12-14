# Escrita do cadastro de regionais e servidores

## Retomada em 11/12/2026

O operador confirmou 17 leitores prontos no Rigel e conferencia SQL de switches
sem divergencia. Isso confirma prontidao, nao migracao integral ou validacao de
todos os fluxos. O sino permanece em PostgreSQL exclusivo, com leitura e escrita
observadas sem falhas na captura enviada.

O operador concluiu a ativacao do modulo separado de VMs em PostgreSQL exclusivo,
com zero VMs e marcador SQL presente. Confirmou HTTP 200 e auditoria primaria
pronta, sem leitura do JSON. O CRUD no navegador ainda nao foi exercitado.
Nao repetir carga, migracoes, criacao de chave ou alteracao de backend de VMs.

## Fronteira atual localizada no codigo

- `GerenciadorRegionais.salvar_regionais` grava a estrutura completa em arquivo
  temporario e substitui `estrutura_regionais.json`. Depois solicita publicacoes
  paralelas de servidores e links. Arquivo e SQL nao formam uma unica transacao.
- Inclusao, alteracao e remocao de servidores regionais chamam esse escritor.
  Alteracoes de regionais e links tambem compartilham a mesma estrutura.
- A API `api_salvar_servidor_regional` chama o gerenciador regional. Trocar apenas
  o leitor SQL da tela nao muda a fonte de autoridade dessas gravacoes.
- O gerenciador legado `GerenciadorServidores` possui outro escritor de
  `servidores.json`, incluindo importacao e CRUD. Nao e correto assumir que os
  dois cadastros sao identicos ou fundi-los automaticamente.
- As rotinas regionais possuem suporte a referencias de senha no cofre existente,
  condicionado a configuracao do cadastro. Essa leitura do codigo nao comprova
  que todos os arquivos produtivos ja usam referencias. Nao ler ou exportar
  credenciais para produzir este levantamento.
- Links automaticos do web tambem chamam salvar_regionais, inclusive em lote;
  nao sao apenas campos cadastrais editados pelo operador.
- executar_tudo le servidores pelo gerenciador, mas o indice regional e os links
  Fortigate possuem leituras diretas do arquivo. Esses caminhos precisam de
  adaptadores antes de retirar a fonte compartilhada, sem mudar a coleta.
- Publicadores SQL de APs, WLANs, switches, VPNs, metadados e contatos SLA ainda
  usam a estrutura regional. Este mapa nao declara esses consumidores migrados.

## Limite desta etapa

`scripts/database/audit_server_persistence.py` analisa somente quatro arquivos de
codigo dos gerenciadores, web e consolidado com AST. Lista funcoes conhecidas e
chamadas esperadas, sem importar os
gerenciadores ou o aplicativo. Nao abre cadastros, cofre ou conexao SQL.

Nao e um detector completo de escritores: aliases, chamadas dinamicas, processos
externos e fluxo de execucao nao sao resolvidos. Uma chamada localizada nao
comprova que foi executada nem que houve commit. Arquivo ausente, sintaxe invalida
ou contrato conhecido nao localizado produz resultado nao confirmado. Chamadas
diretas aos escritores conhecidos fora das funcoes mapeadas tambem bloqueiam o
resultado, incluindo funcoes aninhadas e escopo de modulo nesses arquivos.
O relatorio limita-se a nomes de codigo, linhas e chamadas conhecidas; argumentos
e literais nao sao exportados. Isso nao detecta aliases ou todos os escritores.

## Proxima implementacao delimitada

Preparar a persistencia transacional do cadastro regional efetivamente utilizado
antes de qualquer corte. Preservar codigos, escopo AD, IDs e vinculos; separar
cadastro de observacoes operacionais. Catalogar os consumidores da estrutura
compartilhada antes de retirar o JSON, incluindo links e outros escritores.

Nao migrar credenciais, substituir o cofre ou mudar monitoramento nesta entrega
de cadastro regional. A ativacao vazia do modulo separado de VMs tem procedimento
proprio, ja concluido para o cadastro vazio. Qualquer dependencia que impeca separar o
cadastro deve ser apresentada antes de ampliar o escopo. A politica alvo continua
SQL exclusivo quando ativado, com erro explicito na indisponibilidade, sem criar
um novo fallback operacional JSON.

Nenhum comando de producao, parada, DDL ou alteracao de backend faz parte deste
levantamento. O corte futuro depende de testes sinteticos, revisao de permissao,
backup e um roteiro especifico aprovado para o cadastro em uso.

## Repositorio preparado em 14/12/2026

`services/regional_structure_repository.py` prepara leitura, inicializacao unica
e substituicao transacional da estrutura compartilhada, sem integracao com os
consumidores nesta entrega. Nao importa gerenciadores, nao abre JSON operacional,
nao resolve referencias no cofre, nao cria chave e nao chama equipamentos.

O agregado privado em JSONB preserva campos desconhecidos, listas, codigos, IDs,
referencias e datas declaradas, sem inferir vinculos ou converter horarios. Isso
nao e um novo arquivo JSON nem substitui as tabelas normalizadas existentes.
E a fronteira de compatibilidade da estrutura que hoje e salva inteira: separar
partes antes de adaptar seus escritores poderia apagar links ou outros campos.
Observacoes presentes sao preservadas como declaracoes, nao medicoes comprovadas.
O cadastro legado separado de servidores.json nao e incorporado automaticamente.

Toda substituicao exige a revisao lida. Um UPDATE condicional incrementa a
revisao e recusa estado obsoleto, sem replay, merge automatico ou sobrescrita.
Um conflito futuro precisara ser tratado pelo consumidor, nao ocultado como
sucesso. Inicializacao duplicada e recusada, sem UPSERT. Ausencia do registro
na leitura e erro explicito; um agregado validamente inicializado vazio e distinto.
O retorno so ocorre depois de sair do contexto transacional que confirma commit.
Falha de commit pode exigir conferencia posterior: nao autoriza repetir a escrita.

Campos de segredo conhecidos (senha, password, tokens e community, entre outros)
preenchidos exigem referencias validas, nunca valores em claro. Outros campos,
como usuario e enderecos, permanecem privados no SQL. A validacao nao e um
classificador universal de segredos em campos desconhecidos: o inventario real
precisa ser conferido antes da carga. Este repositorio nao altera o cofre nem
coordena suas escritas com a transacao SQL; isso depende dos futuros adaptadores.

039 apenas prepara uma tabela privada, sem DELETE para o collector e sem grants
para reader/api/PUBLIC. Nao altera regionais, servidores, links ou suas FKs atuais.
Nao executar 039 no Rigel ainda. SQL direto por uma conta autorizada nao passa
pela validacao Python; a conta tecnica continua restrita ao aplicativo.

Os testes usam dados sinteticos e modelo transacional: cobrem concorrencia,
rollback, falha de commit, referencias, preservacao e recusa de dados invalidos.
Ainda nao houve execucao desta migracao ou deste repositorio no PostgreSQL real.
O gerenciador, web, consolidado e publicadores continuam no backend atual; faltam
adaptadores, marcador/trava de ativacao, carga controlada e testes integrados.

## Primeiro adaptador, ainda desativado

`services/regional_structure_storage.py` prepara a selecao explicita do backend.
Sem configuracoes, o gerenciador continua no caminho legado. Duas configuracoes
validas seriam exigidas para SQL exclusivo; configuracao parcial, invalida, fora
de Rigel/producao ou mudada durante a vida do gerenciador bloqueia operacoes,
sem fallback. Fontes personalizadas nao sao substituidas pelo cadastro SQL global.
Esta entrega NAO cria essas configuracoes e elas NAO devem ser ativadas ainda.

`GerenciadorRegionais` passa a ter caminho SQL para carregar, recarregar e salvar,
sem abrir ou regravar a fonte operacional. No SQL, estado e revisao pertencem a
uma sessao por thread: um monitor nao herda a revisao nova de outro escritor e
nao pode salvar seu snapshot antigo como se fosse atual. Depois de erro de escrita,
leituras do estado pendente e novas gravacoes sao bloqueadas ate recarga explicita.
Falha na recarga nao devolve um cadastro vazio nem dados antigos em memoria.
No legado, o comportamento de arquivo e publicacoes existentes e preservado.

As referencias sao resolvidas apenas em memoria no cofre existente. Uma senha
alterada recebe referencia nova aleatoria; o adaptador nunca atualiza o segredo
anterior, inclusive se outro escritor vencer a transacao SQL. A estrutura e
validada antes de gravar novas entradas e os valores sao reconferidos no cofre.
As gravacoes no cofre e SQL nao sao atomicas: conflito ou falha SQL pode deixar
entradas novas sem uso, mas nao altera as referencias do cadastro confirmado.
Nao apagar entradas antigas ou orfas automaticamente. Continua necessario
planejar retencao e recuperacao do cofre antes do corte.

No caminho SQL, salvar nao aciona publicadores que dependem do arquivo legado.
Eles precisam ser adaptados separadamente. Tambem faltam os leitores diretos do
web/consolidado, tratamento HTTP dos erros SQL, conferencias de vinculos nas
tabelas normalizadas e carga/ativacao controladas. O CRUD regional em JSONB nao
atualiza sozinho essas tabelas nem garante suas FKs e autorizacoes de tela.
Nenhuma autorizacao AD foi alterada neste adaptador.

Testes sinteticos cobrem modos legado/SQL, threads concorrentes, cofre indisponivel,
revisao obsoleta, ausencia de fallback e preservacao de referencias existentes.
Nao houve teste do adaptador no PostgreSQL real, ativacao, parada produtiva ou
consulta a equipamentos. Nao executar 039 nem retirar estrutura_regionais.json.

## Leitores diretos do web e consolidado preparados

`read_structure` e `source_available` centralizam a consulta ao cadastro para
metadados. No SQL exclusivo, exigem o caminho canonico, leem o repositorio e
nao consultam a existencia/conteudo do JSON. As referencias de credenciais
permanecem referencias: esta leitura nao abre o cofre. Sem ativacao, preservam
a leitura original do arquivo, incluindo a distincao entre ausencia e erro.

Foram adaptados os indices regionais e links Fortigate do web e consolidado,
a contagem de regionais e a leitura de links das demais regionais no dashboard.
O carregador de servidores continua usando GerenciadorRegionais para resolver
acessos somente em memoria, mas nao exige mais arquivo existente quando o SQL
esta selecionado. Um cadastro SQL vazio nao aciona servidores.json ou Conexoes.txt.
Falha SQL/configuracao e propagada pelos helpers, sem tentar esses cadastros ou
transformar indisponibilidade em sucesso vazio. Os tratamentos de erro mais
externos do aplicativo ainda precisam de revisao antes do corte.

Os testes executam as funcoes reais isoladas por AST, sem importar o aplicativo
ou executar o consolidado. Cobrem fonte JSON retirada, cofre nao consultado para
metadados, referencia preservada, SQL indisponivel, cadastro vazio e comportamento
legado. O mapeamento estatico acompanha os novos caminhos esperados no codigo.

Esta fase nao adapta os publicadores SQL de outros dominios nem sincroniza as
tabelas normalizadas. Permanecem pendentes estes consumidores, o tratamento HTTP,
a carga/ativacao e conferencias transacionais no PostgreSQL real. Atualizar o
codigo nao habilita SQL automaticamente. Nao aplicar 039 nem criar as flags ainda.

## Publicadores de rede e erros HTTP preparados

Os publicadores de APs, WLANs, switches e VPNs passam a obter o catalogo regional
pela fonte selecionada. No SQL, leem o agregado privado sem resolver referencias
no cofre nem consultar o JSON retirado. No legado, preservam o parser estrito
anterior, inclusive a recusa de chaves duplicadas. As projecoes, evidencias de
coleta, horarios e regras de preservacao de cada dominio nao foram alterados.
Falha ao obter regionais impede preparar/salvar a nova publicacao e retorna
False pelo contrato existente, com diagnostico seguro; nao tenta a fonte antiga.
Um retorno True continua indicando o contrato de cada publicador, nao garantia
de que um worker assincrono ja confirmou o commit.

As seis APIs de cadastro/exclusao de regionais, servidores e links distinguem
RegionalStructureError antes do tratamento generico: conflito retorna 409,
dados invalidos 400 e indisponibilidade/nao inicializado 503. O JSON informa
success=false e codigo fixo, sem detalhes do driver/cofre, e orienta conferir
o estado antes de repetir. Nenhuma gravacao e repetida automaticamente. Os
filtros de autenticacao, CSRF e escopo AD existentes nao foram modificados.

Os testes dos handlers executam as funcoes reais isoladas por AST e injetam
falha nas mutacoes, sem importar a aplicacao, chamar equipamentos ou acessar
cofres reais. Os testes dos publicadores cobrem SQL sem arquivo, referencia
preservada e recusa de publicacao em falha; a regressao cobre o parser legado.
O teste de VPN foi executado com config/PROJECT_ROOT temporarios, para nao
carregar configuracao operacional ou criar relatorios na pasta publica.

Esta fase ainda nao adapta SLA, administradores, metadados regionais nem os
leitores de conferencia que comparam com arquivos. A projecao normalizada de
servidores/regionais, os vinculos entre tabelas, a consistencia no corte e os
demais endpoints de coleta/sincronizacao tambem precisam de tratamento antes
de ativar. Nao houve DDL, carga, corte ou validacao desta integracao em SQL real.

## Capturas de SLA, administradores e metadados preparadas

Os tres pollers usam uma captura regional identificada por backend e revisao.
No legado, os bytes e hashes continuam exatamente os do arquivo original.
No SQL, a captura produz bytes canonicos de uma projecao com codigos, nomes,
descricao, estado/UF e publicacao declarada, incluindo origem SQL e revisao no
envelope. Nao inclui servidores, links, usuarios ou referencias de credenciais.
Nao resolve o cofre, converte horarios ou cria arquivo com essa projecao.

Antes de aceitar a captura, os fluxos reconferem os outros arquivos e a origem
regional. Mudanca de revisao, alteracao dos metadados mesmo sem incremento de
revisao ou troca de backend bloqueiam o resultado. No SQL, arquivo ausente nao
e usado como motivo para fallback. A verificacao nao torna planilha, caches,
baseline e SQL uma captura atomica nem substitui os checks posteriores existentes.

Os resumos SQL identificam origem_catalogo_regional=postgresql,
base_hash_catalogo_regional=projecao_sql_versionada e a revisao capturada. Campos
legados como sha256_arquivo_origem de metadados mantem o nome por compatibilidade,
mas nesse modo representam a projecao SQL, NAO um arquivo fisico. Os contratos dos
recibos congelados e as colunas SQL existentes nao foram alterados. A proveniencia
adicional e informada no resumo da captura atual, nao reconstruida a partir de
um recibo historico. Nenhum recibo antigo e reescrito para aparentar origem SQL.

Os builders e regras de vinculo existentes foram mantidos. Os testes verificam
contatos, contas observadas e baseline aprovada sem fusao, planilha/baseline sem
alteracoes, publicacao sem fuso preservada, mudancas concorrentes recusadas e
resumos sem valores privados. Os demais testes cobrem a compatibilidade legada.

Continuam pendentes os leitores/auditorias que conferem diretamente arquivos,
demais consumidores fora desses pollers, projecoes normalizadas e sua transacao
com a autoridade regional, carga e ativacao controladas. Nao executar 039 nem
retirar a fonte operacional. Nenhum banco ou arquivo produtivo foi alterado.

## Gravacao regional e projecao de servidores na mesma transacao

O repositorio regional prepara e valida a projecao cadastral antes de abrir a
conexao. Inicializacao e atualizacao por revisao gravam o agregado privado,
as regionais, os servidores e o marcador de sincronizacao na mesma transacao,
com um unico cursor. A resposta somente e devolvida apos sair do contexto de
commit. Erro de projecao, contagens, monitoramento ou commit nao confirma sucesso.
Conflito de revisao e recusado antes de executar a projecao normalizada.

A rotina existente do publicador de servidores foi separada em um wrapper de
transacao e um escritor que reutiliza o cursor do chamador. O modo legado
mantem as regras anteriores, incluindo ignorar publicacoes antigas. No agregado
SQL, ignorar uma publicacao antiga e motivo de rollback, nao sucesso parcial.
Mesmo com marcador de digest igual, o agregado exige regravar e conferir a
projecao; o marcador sozinho nao dispensa as verificacoes. Publicacoes distintas
no mesmo horario continuam recusadas. Nao se inventa um horario para aceita-las.

As regras existentes preservam observacoes SQL mais recentes, marcam ausencias
sem DELETE/TRUNCATE e nao apagam linhas referenciadas por outros dominios.
Campos desconhecidos, ordem de listas e referencias do cofre permanecem no
agregado; a projecao normalizada recebe somente os campos cadastrais previstos.
Cadastro sem nenhuma regional e aceito explicitamente por este caminho, com
publicacao declarada valida. O publicador legado continua recusando essa entrada.

Os testes usam um modelo transacional com os escritores reais, cobrindo falha
de insercao, leitura de retorno, commit, revisao obsoleta e publicacao antiga,
alem das regressoes do publicador legado. Nao substituem um teste PostgreSQL
real de locks, privilegios, preservacao de observacoes e chaves estrangeiras.

Esta mudanca NAO habilita o backend regional. Antes do corte ainda e necessario
impedir escritores legados/filas antigas de republicar o JSON, adaptar os
leitores de conferencia restantes e concluir carga, ativacao e testes SQL reais.
Links e demais dominios nao ganham uma projecao transacional por esta mudanca.
Nao aplicar 039 nem criar flags ou retirar o JSON operacional nesta etapa.

## Bloqueio cooperativo dos escritores legados de servidores

O publicador/sincronizador de servidores e o importador inicial agora obtem o
mesmo advisory lock transacional que inicializacao e gravacao do agregado SQL.
A ordem e: lock de autoridade, agregado quando aplicavel, tabelas normalizadas.
O lock e liberado pelo commit/rollback do chamador, sem conexao auxiliar.

Depois de obter o lock, o escritor legado verifica se a tabela 039 existe e,
se existir, se possui a linha primaria id=1. Com autoridade inicializada, recusa
a gravacao antes dos locks de tabela e de qualquer INSERT/UPDATE, mesmo que
flags locais tenham desaparecido. Tabela ausente ou ainda sem linha permite o
comportamento legado. Resultado ambiguo, erro de consulta/lock ou privilegio
insuficiente nao autoriza gravacao. Nenhum payload ou segredo e consultado.

A verificacao exige READ COMMITTED para nao reutilizar uma visao SQL anterior
a ativacao depois de aguardar o lock. O importador inicial configura esse nivel
antes da primeira consulta; o publicador e o repositorio ja o configuravam.
Se uma publicacao legada obtiver o lock primeiro, conclui ou reverte antes da
inicializacao primaria. Se a inicializacao concluir primeiro, a verificacao
posterior do escritor legado encontra a linha primaria e bloqueia a publicacao.

O enfileiramento e o consumo pelo worker tambem reconferem a selecao local.
Modo SQL nao enfileira novas capturas legadas e descarta entradas antigas sem
abrir conexao. Configuracao invalida e tratada como falha, nao como autorizacao.
O check SQL continua necessario para mudancas entre o check local e a gravacao.

Trata-se de protocolo cooperativo entre os caminhos atualizados, NAO de trigger,
revogacao de privilegios ou protecao contra SQL arbitrario/versoes antigas.
No corte, todos os processos antigos devem ser parados e reiniciados com o codigo
atual; o lock nao obriga um binario antigo a respeitar o protocolo. Publicadores
de outros dominios, leitores restantes, ativacao e tratamento de indisponibilidade
continuam exigindo revisao. Nao ha rollback automatico de backend por remover flags.

Os testes sinteticos cobrem ordem do lock, autoridade surgindo enquanto um
escritor aguardava, bloqueio dos dois caminhos reais, isolamento inadequado,
falhas/retornos ambiguos e descarte de fila apos selecao SQL. Nao executam locks
no PostgreSQL real nem comprovam os privilegios produtivos dessas funcoes.
Nenhuma migracao/flag foi aplicada; 039 continua aguardando o corte controlado.

## Conferencia de servidores preparada para autoridade SQL

O leitor opcional de cadastro de servidores e a auditoria detalhada passam a
respeitar a selecao da origem regional. No legado, preservam a leitura estrita
do JSON, a comparacao com SQL e suas regras anteriores. No modo primario SQL,
nao consultam o arquivo nem resolvem referencias no cofre: leem o agregado
privado, a projecao normalizada e o marcador com uma unica conexao/cursor em
REPEATABLE READ READ ONLY. A transacao e configurada antes da primeira consulta.

A validacao do agregado exige versao, revisao e estrutura validas. As regras
existentes continuam conferindo os campos cadastrais, regionais e marcador;
um digest igual nao dispensa a comparacao das linhas. Ausencia de autoridade,
divergencia ou indisponibilidade nao vira um cadastro vazio aprovado e nao
aciona leitura do JSON antigo. Um cadastro SQL explicitamente vazio com
publicacao e marcador correspondentes e aceito. Troca de backend durante a
leitura do worker invalida o resultado.

A auditoria detalhada identifica origem_cadastro=postgresql, a revisao lida,
cadastro_json_lido=false e cadastro_e_banco_capturados_atomicamente=true somente
no caminho que le todas essas fontes no mesmo snapshot SQL. A conferencia legada
continua declarando atomicidade=false. Nomes, IPs, referencias e credenciais
nao sao impressos no relatorio.

O leitor opcional continua limitado aos campos cadastrais: nao projeta status,
tempos de resposta, datas de observacao ou credenciais. Em falha, sua camada
de enriquecimento conserva o registro recebido; isso NAO constitui fallback
para JSON no modo primario. A obtencao desse registro permanece responsabilidade
do gerenciador regional e os tratamentos externos ainda precisam de revisao.

Os testes sinteticos exercitam o caminho real de leitura, a conexao unica,
cadastro vazio, fonte/versao/revisao invalidas, divergencias, erro SQL e mudanca
de backend, proibindo acesso ao arquivo e ao cofre. Nao substituem teste SQL
real, teste de privilegios ou CRUD pelo navegador. Nao aplicar 039 ou flags;
o corte continua dependendo da revisao dos demais consumidores e da ativacao.

## Observacoes confirmadas de links na transacao regional

O repositorio regional prepara a projecao de links antes de conectar e grava as
observacoes confirmadas depois das regionais/servidores, com o mesmo cursor e
commit do agregado. Falha no link, marcador ou commit reverte a transacao inteira.
O escritor reutilizado nao configura uma nova transacao nem grava o checkpoint
JSON de links. A validacao do agregado continua recusando segredos em texto puro.

Somente links_internet_auto com coleta_status_confirmada=true e evidencia
nativa reconhecida sao projetados. A lista manual links continua no agregado,
sem ser convertida em observacao de rede. A publicacao regional nao substitui
coletado_em: os horarios continuam sendo os da resposta confirmada, pelas regras
anteriores. Observacoes SQL mais novas sao preservadas; conflito no mesmo instante
e recusado. Ausencia de links ou falta de coleta confirmada nao apaga historico,
nao gera nova medicao e nao impede gravar o cadastro. O modo legado continua
recusando uma publicacao sem nenhuma observacao confirmada.

O publicador/sincronizador e o importador inicial legados de links usam o mesmo
protocolo cooperativo de lock/autoridade dos servidores. Uma autoridade SQL
inicializada bloqueia esses escritores antes de alterar tabelas. Enfileiramento
e consumo pelo worker tambem verificam o modo local: no SQL primario, nao ha
novo checkpoint nem submissao legada; itens antigos da fila nao abrem conexao.
Isso nao substitui parar todos os processos antigos na ativacao.

Os testes sinteticos cobrem commit conjunto, rollback depois de inserir link,
conflito de horario, preservacao de observacao mais nova, ausencia sem exclusao,
falha de commit, bloqueio dos escritores legados e descarte de fila. Nao houve
consulta a equipamentos, DDL, carga ou execucao desta integracao em PostgreSQL real.

O leitor de links ainda precisa deixar de exigir seu checkpoint legado no modo
primario; sua autoridade e os tratamentos externos de coleta ainda estao pendentes.
Esta etapa nao autoriza executar 039, criar flags nem retirar arquivos operacionais.

## Leitor de links sem checkpoint no modo primario

O worker de links agora respeita a origem regional selecionada. No legado,
preserva a conferencia entre arquivo, checkpoint e SQL. No modo primario, le
agregado, observacoes normalizadas e marcadores na mesma transacao REPEATABLE
READ READ ONLY, sem ler o JSON regional ou checkpoint, resolver cofre ou coletar
equipamentos. Erro ou troca de backend durante a leitura invalida o resultado.

Somente identidades atuais com coleta confirmada entram na projecao. Linhas
historicas, links manuais e links sem confirmacao nao sao adotados como atuais.
SQL mais recente pode ser usado somente com cadastro/vinculo compativel,
indicador ativo igual, horario valido e marcador correspondente ao conteudo SQL.
Coleta futura, fonte mais nova que SQL, conflito no mesmo instante, ausencia,
duplicidade ou marcador divergente bloqueiam a leitura. O builder nativo e
reutilizado para validar os campos da observacao SQL, sem criar arquivo.

Sem observacoes confirmadas no agregado, a projecao e vazia: isso nao declara
historico SQL removido ou validado. Os controles existentes de identidade,
manutencao, dados locais mais recentes e diagnosticos brutos nas telas permanecem.
O nome historico do contador cache_local indica registro de entrada conservado;
nao significa autorizacao para reler JSON quando o cadastro primario esta em SQL.

As fixtures legadas de links isolam tambem as flags regionais em pasta temporaria.
Uma regressao executa a suite legada com selecao SQL externa simulada e conexoes
reais proibidas. O caminho primario usa somente cursor e dados sinteticos nos
testes. Isso nao comprova privilegios, locks ou corte em PostgreSQL real.

## Reta final do corte regional

1. Concluir a preparacao de carga/ativacao e revisar os consumidores/tratamentos
   externos restantes, incluindo auditorias explicitas ainda voltadas ao legado.
2. Ensaiar carga, consistencia, privilegios e concorrencia em banco isolado
   restaurado de backup, sem equipamentos e sem ativar o aplicativo produtivo.
3. Fazer o corte aprovado com escritores pausados, carga atomica, selecao SQL,
   reinicio e conferencia funcional/SQL. Nenhuma etapa e autorizada por atualizar
   codigo ou por um teste sintetico passar.

Baterias unitarias devem rodar no desenvolvimento com dependencias isoladas.
No Rigel, usar conferencias operacionais somente de leitura e o ensaio isolado,
nao suites legadas que possam herdar configuracao, cofre ou banco produtivo.
039 e flags regionais continuam pendentes do procedimento de corte.

## Ferramenta de carga e ensaio preparada

`scripts/database/migrate_regional_structure.py` oferece quatro modos sem criar
flags, retirar JSON, criar tabelas ou iniciar equipamentos:

- Sem argumentos: simula a carga do cadastro regional canonico. Le somente a
  origem e gera contagens/digest; nao abre banco ou cofre nem grava arquivos.
- `--check-database`: confere agregado, servidores, regionais, links atuais e
  marcadores no mesmo snapshot SQL somente de leitura, sem ler o JSON/cofre.
- `--rehearse-db`: exercita a inicializacao no banco isolado e sempre executa
  rollback/close, sem entrar em um contexto que confirme commit. Exige o digest
  da simulacao e admite somente nomes no formato
  sentinel_regional_rehearsal_YYYYMMDD_HHMMSS_mmm. Nunca admite sentinel/postgres.
- `--apply`: carga produtiva unica, exigindo digest, origem canonica,
  --writers-stopped e --runtime-account-confirmed. Usa a verificacao de web/monitor
  parado ja existente, sem acessar o cadastro de VMs. Confere as referencias do
  cofre em memoria antes de conectar e recusa carga em autoridade ja inicializada.

A origem e validada pelos builders existentes. Credenciais em texto puro nos
campos sensiveis conhecidos sao recusadas, nao convertidas, importadas ou
publicadas em hash. Referencias existentes sao preservadas; o script nao cria,
sobrescreve ou remove segredos. Nao se trata de detector universal de segredos
em campos desconhecidos. Datas declaradas, campos desconhecidos e ordem das
listas sao preservados. A carga inicial recusa catalogo sem nenhuma regional.

O digest publico cobre apenas projecoes cadastrais, observacoes confirmadas,
publicacao declarada e referencias, nao todos os campos legados arbitrarios.
Nao e um hash publico de valores desconhecidos potencialmente sensiveis.
O hash dos bytes integrais fica somente em memoria, privado, para conferir
mudancas durante a operacao. O digest publico nao equivale a aprovar/revisar
campos desconhecidos: a origem congelada e sua revisao operacional continuam
necessarias. O payload completo e preservado na carga e conferido no retorno.

O callback de verificacao da origem roda dentro da transacao antes do commit;
alteracao dos bytes cancela agregado e projecoes juntos. Nao substitui pausar
todos os escritores: arquivo e banco nao se tornam atomicamente capturados.
O ensaio deve usar copia congelada e restrita da origem para evitar mudancas
do arquivo vivo. Nenhuma equivalencia de credencial e inferida por nome.

039 agora permite tambem esse nome estrito de banco isolado, mantendo os guards
de porta 5433 e data_directory. No ensaio, a identidade deve ser exatamente o
banco solicitado e sentinel_collector. No caminho produtivo, a identidade
padrao do repositorio continua exigindo sentinel/collector/5433.
Restaurar o banco isolado precisa preservar proprietarios e ACLs das tabelas;
usar --no-owner/--no-privileges sem recompor esses contratos invalida o ensaio.
Nenhum comando de criacao/restauracao/DDL foi executado nesta preparacao.

Falhas informam etapa, codigo fixo e SQLSTATE sanitizado, sem mensagem do driver.
Quando uma carga produtiva foi tentada, o resultado pode ser incerto: nao repetir
ate conferir SQL. --check-database nao repete a carga nem altera configuracao.
O retorno de carga confirmada NAO significa backend ativado ou aplicativo pronto.

Os testes usam cursores/modelos transacionais sinteticos. Cobrem fontes invalidas,
digest, referencias, identidade, rollback obrigatorio, falha antes do commit,
mudanca de origem e leitura SQL independente do arquivo. Antes de aplicar 039
ou executar carga, ainda e necessario revisar o plano operacional e ensaiar no
banco isolado. O unico comando indicado agora no Rigel e a simulacao sem banco.

## Orquestracao do ensaio isolado

Depois da simulacao aprovada, `scripts/database/rehearse_regional_structure.ps1`
prepara e executa o ensaio em um unico comando. `-SomentePlano` funciona sem
Rigel/PostgreSQL e nao cria arquivos. A execucao real exige Rigel, producao e a
mesma conta Windows da tarefa web; usa o cofre ja existente, sem recriar chaves.

O script confere instancia/porta/diretorio e ausencia da tabela 039 em producao.
Cria pasta nova com ACL somente para a conta atual, SYSTEM e Administradores;
faz backup custom de sentinel, confere o catalogo e congela o JSON numa copia
restrita. Simula essa copia para obter seu digest atualizado: nao reutiliza o
digest de uma publicacao viva anterior. A restauracao ocorre em banco novo com
nome estrito, CONNECT publico revogado antes de restaurar dados, preservando
proprietarios e ACLs. Nao cria/altera roles globais.

A senha solicitada pelos utilitarios PostgreSQL e a de sentinel_admin, nao a
chave recuperavel de VMs. A conta precisa das permissoes ja existentes para
backup, criacao de banco, restauracao com proprietarios e SET ROLE sentinel_owner;
falha nao autoriza elevar privilegios automaticamente.

039 e aplicada SOMENTE no banco isolado. A carga usa --rehearse-db e rollback
obrigatorio; uma consulta posterior confirma autoridade isolada vazia. Backup,
copia e banco temporario sao mantidos para conferencia, inclusive em falha.
Nao repetir automaticamente uma execucao interrompida nem enviar logs brutos
com dados. O script nao para web/escritores, nao altera flags, nao grava no banco
sentinel e nao consulta equipamentos. Backup pode consumir recursos; executar
em janela apropriada. A fonte congelada e o dump nao sao capturados atomicamente;
divergencia temporal pode recusar o ensaio, sem modificar producao.

O sucesso comprova restauracao e inicializacao revertida nessa copia, com as
referencias decifraveis nessa conta. Nao comprova concorrencia real, CRUD pelo
navegador, operacao sem banco ou prontidao do corte. Testes locais verificam
sintaxe PowerShell, plano sem efeitos, bloqueio fora do Rigel e contratos do
orquestrador; o ensaio PostgreSQL real ainda depende da execucao operacional.

## Consumidores externos e falhas HTTP no corte

O dashboard de seguranca usa o adapter regional para nomes e descricoes, sem
resolver referencias do cofre nem ler o JSON no modo primario. O mesmo cadastro
lido uma vez e reutilizado para os matchers dessa geracao. Falha SQL e propagada,
nao convertida em cadastro vazio; um agregado SQL explicitamente vazio nao adota
firewalls historicos do cache como regionais atuais. As regras legadas de
correspondencia e os demais caches de evidencia nao sao migrados nesta etapa.

As duas entradas de inicializacao web consultam a disponibilidade pelo adapter,
sem exigir a existencia do JSON aposentado. A entrada principal usa caminhos
absolutos da raiz do projeto, inclusive quando chamada de outro diretorio.

O Flask registra tratamento para RegionalStructureError, com corpo fixo e
HTTP 503 para indisponibilidade/ausencia de autoridade, 409 para conflito e 400
para dados invalidos. Rotas de leitura/formularios regionais, listagens de
regionais/switches/firewalls e APIs de hardware, conectividade e sincronizacao
propagam esse erro antes dos tratamentos genericos. Uma falha regional nao vira
redirecionamento de sucesso, listagem vazia ou fallback de coleta de equipamento.
Os tratamentos de outros erros e o controle de acesso existente permanecem.

A auditoria detalhada de links tambem seleciona a autoridade regional. No modo
primario, le agregado/observacoes/marcadores no mesmo snapshot SQL somente de
leitura e valida as observacoes atuais com o leitor nativo. Nao le checkpoint,
JSON ou cofre, nao adota historico como atual e recusa mudanca de backend durante
a operacao. O relatorio distingue esse escopo da publicacao acumulada legada;
nao afirma equivalencia integral de todos os registros historicos.

Os testes novos executam as funcoes reais em isolamento, incluindo respostas
Flask, falhas SQL, ausencia de arquivos, cadastro vazio e troca de backend.
Fixtures legadas de auditoria/dashboard isolam a selecao do backend; a fixture
SD-WAN isola decoradores e o catalogo de exibicao. Nao rodar suites unitarias no
Rigel. Esta alteracao nao executa DDL/carga, nao ativa flags nem retira arquivos.

## Corte regional em producao

`scripts/database/activate_regional_structure.ps1 -SomentePlano` apenas descreve
o procedimento, sem dependencias produtivas. Sem esse parametro, o script faz
o corte REAL e exige janela de indisponibilidade, ensaio isolado aprovado e
todos os outros escritores regionais pausados pelo operador. Isso inclui
consolidado, CLI, coletores e tarefas externas; o script controla somente a
tarefa/monitor web conhecidos, nao descobre todos os escritores possiveis.

Executar PowerShell elevado na MESMA conta Windows da tarefa web. As senhas
pedidas pelos utilitarios sao de sentinel_admin, nao a chave de VMs. O script
confere maquina/perfil/conta, recusa flags existentes e autoridade 039 existente,
e pede ATIVAR SQL antes de qualquer alteracao. Nao e ferramenta de retomada de
corte parcial: falha exige conferencia por etapa, nao nova execucao automatica.

O backup novo fica em pasta restrita (conta atual, SYSTEM, Administradores).
Seu catalogo e conferido; este dump novo nao e restaurado pelo script de corte.
A restauracao e carga revertida ja precisam ter sido aprovadas no ensaio.
DDL 039 ocorre antes da parada web. Em seguida, a tarefa e desabilitada para
impedir inicio automatico durante um resultado de commit incerto, e web/monitor
sao parados pelo gerenciador existente. O importador confere a parada de forma
independente antes de gravar. Nao reiniciar a maquina nem iniciar outros
escritores durante o corte.

A origem final e congelada apos solicitar a parada. O digest e os bytes sao
conferidos, a carga e unica e agregado/projecoes sao confirmados em SQL antes de
criar flags absolutas com CreateNew (sem sobrescrever configuracoes). Uma
sondagem independente confirma enabled() SQL; guard e config parciais falham
fechado. O JSON e retirado do caminho operacional para a pasta restrita, com
conferencia dos bytes. O arquivo congelado e mantido como copia de seguranca,
nao como fallback da aplicacao. Backup, JSON e SQL nao sao uma captura atomica;
pausar escritores continua sendo requisito real, nao apenas texto da interface.

Somente depois da selecao SQL a tarefa e reabilitada e o web iniciado. O script
aguarda HTTP 200 em /healthz e faz conferencia SQL final. Isso comprova vivacidade
web e consistencia lida, nao CRUD autenticado, coleta remota ou todos os dominios
do Sentinel migrados. Outros escritores devem voltar somente com codigo atual
e depois da conferencia funcional do cadastro regional.

Se falhar antes de tentar carga, pode solicitar reinicio legado, pois a
autoridade nao foi carregada. Depois de uma tentativa de carga, nao reinicia
legado nem remove flags automaticamente: commit incerto mantem a tarefa
desabilitada, e falhas posteriores preservam SQL selecionado. Enviar somente
etapa/retorno sanitizado. Nao repetir carga, reabilitar tarefas ou restaurar o
JSON sem conferir o estado. Os testes do orquestrador cobrem sintaxe/plano e
contratos de seguranca; nao executam corte real nem simulam todos os defeitos
possiveis de Windows/PostgreSQL. A carga subjacente e coberta pelos testes e
pelo ensaio SQL real anterior, nao por executar ativacao no desenvolvimento.

## Retomada apos commit confirmado e conferencia interrompida

O leitor de links normaliza horarios SQL com fuso para UTC antes de recompor
o hash da evidencia. PostgreSQL pode devolver timestamptz em -03:00, embora o
marcador tenha sido produzido em UTC; o instante equivalente nao pode invalidar
esse marcador. A normalizacao ocorre somente na leitura, sem recalcular ou
gravar marcadores e sem reinterpretar datas sem fuso. Instante/conteudo realmente
divergente continua recusado. A falha identificada no leitor foi reproduzida com
dados sinteticos; a conferencia real ainda precisa passar depois da correcao.

Quando a carga confirmou commit mas parou ANTES de criar flags/retirar JSON,
usar o mesmo script com `-RetomarCargaConfirmada -BackupDirectory <pasta>`.
Esse modo exige tarefa ja desabilitada, conta/elevacao corretas, flags ausentes,
web/monitor parados e pasta regional-cutover estrita sob o diretorio de backups.
Recusa copia congelada/dump ausente ou redirecionado e retirada ja iniciada.
Pede RETOMAR SQL com os demais escritores ainda pausados.

A retomada NAO executa backup novo, DDL, --apply ou initialize. Compara os bytes
do JSON vivo com a copia congelada e confere agregado/projecoes/marcadores em
SQL somente de leitura. `--check-database --verify-source` compara tambem o
payload completo com a origem canonica, incluindo campos fora do digest publico;
nao resolve credenciais nem grava. Divergencia conserva a parada e impede flags.

Somente com revisao inicial, digest e conteudo integral correspondentes continua
na selecao SQL, retirada do JSON e reinicio do procedimento original. Falha nao
autoriza voltar ao legado. Esse modo nao recupera automaticamente cortes que
ja criaram alguma flag ou retiraram o arquivo. Testes cobrem offsets SQL -03:00
e +05:45, formato inet /32, hash UTC preservado e horario realmente diferente
recusado. O ensaio anterior sem commit nao exercitava essa leitura posterior;
a regressao agora executa o inspetor real com esses formatos de retorno SQL.

## Custo das leituras depois do corte

A revisao de desempenho encontrou multiplicacao de trabalho no caminho SQL:
listar_regionais recarregava o agregado, e obter_regional recarregava novamente
para cada item. Com 51 regionais, a tela de switches podia fazer 52 recargas.
Cada sessao ainda consultava as 76 referencias individuais por store.get,
reabrindo e bloqueando o arquivo do cofre a cada referencia. Esses numeros sao
contagens do caminho de codigo, nao tempos medidos no Rigel nem prova de causa
unica para qualquer lentidao.

Leituras de exibicao SQL agora usam o agregado com referencias, sem decifrar
credenciais de servidores. Escopo e demais usos compartilham essa leitura
somente no GET/HEAD corrente, nunca entre usuarios/requisicoes ou por TTL.
POST e chamadas fora de requisicao continuam lendo novamente. Erro SQL nao usa
JSON nem dados de uma requisicao anterior. Regionais, detalhe, inventario de
servidores, links, switches e mapeamento de firewalls usam esse caminho.

Quando credenciais sao realmente necessarias, a sessao usa get_many para ler o
cofre em lote. A compatibilidade com stores antigos que so oferecem get e
mantida; falha de get_many nao aciona fallback individual. Retornos incompletos,
extras ou valores invalidos continuam bloqueando a operacao. Save preserva
verificacao das referencias e CAS; nao ganha cache que contorne indisponibilidade.
O preparo da coleta geral de links usa um unico snapshot resolvido, mantendo
a recarga independente feita antes de persistir o resultado coletado.

O tempo regional_catalog passa a integrar o Server-Timing e o log agregado
[performance] existentes. Comparar endpoint/app_ms/regional_catalog_ms depois
do reinicio permite medir o efeito real sem exportar parametros ou identidades.
Os testes verificam chamadas e isolamento com dados sinteticos; nao simulam
latencia real de DPAPI, disco, PostgreSQL ou equipamentos.

## Navegacao e notificacoes assincronas

Os logs do Rigel mostraram 1,5 a 5,7 segundos na montagem de notificacoes,
inclusive durante a renderizacao HTML. O sino agora inicia pela API assincrona
ja existente: a pagina mostra carregamento, nao uma confirmacao de zero alertas.
Estado por usuario, filtros de acesso e confirmacao SQL das acoes permanecem
na API; nenhuma marca ou alerta e compartilhado entre usuarios por cache novo.

A tela de antenas ainda fazia obter_regional para cada codigo e foi adaptada
ao snapshot de exibicao unico por requisicao, sem resolver senhas de servidores.
O log mediu 36 segundos nessa tela, mas apenas 2,6 segundos eram notificacoes;
nao se atribui todo esse tempo ao sino nem se afirma uma melhoria ja medida.

Etapas display_servers, display_aps, notification_servers, notification_switches,
notification_aps e notification_admins integram o diagnostico agregado existente.
Os testes de regressoes usam somente dados sinteticos no desenvolvimento.
Esta alteracao exige publicacao e reinicio web, nao DDL nem nova carga SQL.
A latencia restante da API e das paginas deve ser comparada no Rigel apos
a publicacao; prontidao HTTP nao comprova desempenho de navegacao.

### Validacoes WLAN e RF em lote

A medicao posterior confirmou notifications_ms=0 no HTML, mas display_aps
ainda levou 3 a 4 segundos. validate_catalog de WLAN copiava o snapshot inteiro
para cada regional e a validacao RF consultava a flag de configuracao para cada
AP. Agora cada validacao adquire um snapshot em memoria para o lote autorizado.
Nao ha consulta SQL, coleta nem cache novo entre requisicoes nessa alteracao.
Consultas individuais continuam disponiveis e cada novo lote verifica contexto,
habilitacao e TTL. Identidade, conteudo, manutencao e escopo continuam validados
por registro. Contagens de concordancia e dados exibidos sao preservados.

Regressoes sinteticas exercitam 51 regionais com uma copia WLAN e 120 APs
sem reler a flag por AP, incluindo indisponibilidade, expiracao e filtros.
Essas contagens nao representam uma latencia ja confirmada no Rigel.
Server-Timing agora separa ap_validation, wlan_validation e radio_validation;
catalog_projection e connectivity_projection discriminam o custo dos servidores.
Os tempos se sobrepoem a display_aps e notification_servers; nao devem ser somados.

### Manutencao sem consulta remota durante a navegacao

O log posterior mostrou Regionais em 3,8 a 4,3 segundos e Firewalls em 11,8
segundos. O caminho HTML de Firewalls ainda forcava consultas Zabbix de
manutencao mesmo exibindo inventario coletado. Regionais e o filtro UniFi
tambem podiam consultar o Zabbix ao montar a pagina.

Esses tres caminhos agora usam uma observacao de manutencao somente em memoria,
atualizada em segundo plano, com renovacao em 60 segundos e validade maxima de
120 segundos desde o inicio da consulta. Um unico worker por gerenciador evita
multiplicacao de chamadas concorrentes. O lote usa host.get e maintenance.get
e mantem separados vinculos diretos e janelas de grupos. Erros e respostas
parciais nunca sao publicados como lista vazia; o ultimo lote valido expira.

Sem lote valido, a pagina preserva as marcacoes de origem e mostra aviso de
manutencao indisponivel/em atualizacao, sem confirmar ausencia. Nao ha JSON novo,
alteracao de cadastro SQL nem mudanca nas regras de escopo. Acoes explicitas e
coletas fora da exibicao preservam suas consultas sincronicamente.

Abrir Firewalls sem inventario tambem nao inicia mais coleta FortiManager.
O aviso de inventario indisponivel orienta aguardar a coleta ou solicitar uma
atualizacao. maintenance_read integra o diagnostico agregado, sem identidades.
A ausencia dessa chamada remota no HTML e coberta por testes sinteticos; o tempo
resultante de navegacao ainda precisa ser medido no Rigel apos publicacao.

## Retomada da conectividade apos o corte regional

A conferencia de producao confirmou 51 regionais, 76 servidores, 83 links e
17 leitores prontos, sem leitura do cadastro JSON pela auditoria regional.
Entretanto, a telemetria de conectividade mostrava apenas cache local.
Na revisao, capture_server_connectivity.capture_current e o monitor ICMP
poll_catalog ainda abriam diretamente estrutura_regionais.json, ja retirado.
Essa dependencia e uma causa concreta de interrupcao da captura/publicacao;
a telemetria, isoladamente, nao comprova que seja a unica causa de fallback.

Ambos agora selecionam a autoridade regional configurada. No modo SQL, uma
projecao privada versionada inclui somente codigo regional, ID, IP e ativo.
Nomes, senhas, referencias de cofre e declaracoes tecnicas nao integram essa
projecao. O hash sha256_cadastro passa a representar os bytes dessa projecao,
incluindo sua revisao, nao os bytes de um arquivo legado. A revisao e o conteudo
sao conferidos novamente antes de aceitar a captura ou iniciar as sondagens.
Mudanca de backend, revisao, conteudo ou indisponibilidade bloqueia a operacao;
nao ha retorno ao cadastro JSON. O modo legado explicito preserva sua leitura.

A captura continua sem executar ping. O monitor mantem as sondagens automaticas
existentes, deduplicacao, limite paralelo e respeito a servidores inativos.
O espelho automatico e a auditoria SQL reutilizam a mesma captura adaptada.
O envelope de observacoes, fonte inicial, tabelas e regras de sincronizacao nao
mudam; nao ha carga inicial ou DDL a repetir. A CLI informa o acesso SQL quando
le o cadastro primario. A conexao SQL usa o acesso existente, sem decifrar
credenciais dos servidores.

As observacoes ICMP locais ainda sao fonte do espelho e podem ser preferidas
quando mais novas. Esta correcao nao declara conectividade SQL exclusiva nem
remove seus arquivos de observacao. Publicar e reiniciar o web retoma os workers
instalados; conferir depois com audit_server_connectivity_postgres.py, somente
leitura. Testes sinteticos nao comprovam recuperacao ja ocorrida no Rigel.
