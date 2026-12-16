# Observacoes completas de switches: preparacao SQL

## Fronteira com os metadados ja migrados

Os ajustes de modelo/local/CORE pertencem a `switch_metadata_storage` e a 040.
Esta etapa trata outra fonte: `output/switches_status_cache.json`, publicada por
`GerenciadorSwitches._salvar_status_cache`, contendo inventario/status recebido,
manutencao, motivos e textos de alertas. Nao repete a carga de metadados.
O gerenciador preserva entradas `local_only` nas atualizacoes do Zabbix e tambem
possui gravacoes de um unico switch, que hoje fazem read/modify/write do arquivo.
Esses dois comportamentos precisam de concorrencia explicita no futuro SQL.

O grupo `switches` do estado operacional e uma projecao derivada, nao substitui
a captura nativa. O inventario de firmware e os jobs SQLite sao outra fronteira:
nao sao lidos, copiados, migrados ou acionados por esta simulacao. Credenciais
permanecem no cofre; campos desconhecidos bloqueiam o digest sem serem impressos.

## Simulacao da fonte completa

```powershell
& 'C:\Automacao\.venv31410\Scripts\python.exe' -B -X utf8 `
    'C:\Automacao\scripts\database\audit_switch_observation_source.py'
```

A saida contem somente contagens/categorias e digest canonico do documento
completo. Nomes/hostids/IPs, motivos, alertas e valores dos campos nao sao
exportados. O digest inclui campos ausentes/nulos, texto dos motivos e ordem
dos alertas; nao e hash de credencial. Espacos, aliases e datas permanecem no
documento original, sem fusao de identidades ou inferencia de regional.

Identidade de Zabbix exige hostid decimal positivo; hostid numerico e textual
equivalentes nao podem representar duas entradas. `local_only=true` usa o nome
local segundo a separacao de origem ja existente, sem inventar hostid de Zabbix.
Nomes locais que colidem apos casefold bloqueiam a simulacao, nao sao fundidos.
Endereco/regional ausentes nao significam equipamento inexistente ou global.
Rotulo regional preenchido nao comprova vinculo SQL nem autorizacao AD.

O arquivo e limitado a 16 MB e lido novamente para conferir estabilidade.
JSON duplicado, nao finito, tipo invalido, data invalida, identidade repetida,
campo desconhecido ou alteracao durante a leitura impedem confirmar o digest.
Vazio exige `--allow-empty` para simulacao; nao autoriza apagar dados reais.

Este comando nao importa o aplicativo/gerenciador, abre cofre, acessa SQL/SQLite,
consulta equipamentos, grava fonte ou altera backend. Os testes usam somente
capturas sinteticas. Ainda e necessario conferir a captura real do Rigel antes
de definir a carga e integrar leitores/publicadores. Nenhuma DDL ou ativacao SQL
das observacoes de switches e executada nesta etapa.

## Captura Real Conferida Em 16/12/2026

O retorno do Rigel trouxe 173 registros, todos com identidade Zabbix valida e
sem duplicidades/campos desconhecidos. Declarou 163 online, 10 em manutencao,
173 horarios sem fuso e nenhuma lista de alerta invalida. Todos tinham rotulo
regional preenchido, o que nao comprova vinculo SQL. Digest recebido:
`5b067d8667f0a14e37f5e337862cee02ce75ece83115ec276ec618b5f025da9a`.
Metadados SQL e firmware SQLite nao foram consultados/aplicados nessa captura.

## Repositorio Inativo E Atualizacoes Parciais

046 prepara `operacional.switch_observation_runtime`: documento restrito,
versao 1, linha unica, revisao e horario de persistencia separado dos horarios
de verificacao. Sem acesso PUBLIC/reader/api, DELETE, novas roles ou alteracoes
no inventario atual. Nomes, motivos e alertas completos ficam sob o papel tecnico
existente; nenhuma rota nova expõe esse documento.

O repositorio preserva campos, listas, valores nulos/ausentes e datas textuais.
Publicacao exige a revisao esperada e tipo explicito de inventario. Na parcial,
somente as identidades informadas sao atualizadas; rename Zabbix e reconhecido
por hostid exato, nao por IP/regional. Na completa, entradas locais anteriores
sao preservadas quando nao vierem do Zabbix. Colisao de nome com identidade
diferente interrompe a transacao. Linha bloqueada/CAS impede sobrescrever uma
revisao mais nova; falha de commit nao confirma publicacao.

O backend e opt-in e permanece desativado ate o corte proprio descrito abaixo.
A auditoria primaria, os caminhos de cadastro/exclusao local e a ativacao
retomavel estao preparados e testados localmente. Nao aplicar 046 manualmente
em producao nem usar o repositorio como atalho de carga.

## Ensaio Isolado Com Restauracao E Rollback

```powershell
& '.\scripts\database\rehearse_switch_observation.ps1'
```

Executar no Rigel na conta Windows da tarefa web. O script confere destino e
046 ausente em producao, cria pasta com ACL restrita antes da copia, exibe a
simulacao atual e pede `ENSAIAR`. A captura pode mudar por uma coleta legitima;
conferir as contagens exibidas. `-ExpectedDigest` e opcional para exigir uma
captura previamente congelada/revisada, sem aceitar alteracao automatica.

Faz dump novo e restaura em `sentinel_switch_observation_rehearsal_...`, com
ownership/grants preservados, banco sem acesso PUBLIC e CONNECT do collector.
Aplica 046 somente nesse banco. O migrador exige nome isolado, conta e porta,
rejeita autocommit e sempre executa rollback/close. Depois exige autoridade
vazia e compara em privado `regionais`, `switches` e `sincronizacoes_switches`
com o estado anterior. O documento carregado no ensaio deve conferir integralmente.
Backup, copia e banco isolado sao mantidos; nao ha exclusao automatica.

`migrate_switch_observation.py` simula por padrao; `--check-database` e somente
leitura, sem precisar do JSON. `--rehearse-db` sempre reverte. O modo `--apply`
foi preparado para o roteiro de ativacao abaixo e exige origem canonica,
digest, conta Windows confirmada e web/outros escritores parados. O migrador
nao altera flags ou seleciona backend. Falha exige conferir a etapa/retorno sem
repetir automaticamente; nao enviar arquivos brutos ou segredos.

## Ensaio Inicial Confirmado

O operador confirmou 173 registros no ensaio de 16/12/2026, com rollback e
espelho legado preservado. Digest da copia:
`45a3d23d83606d67f2b9043771f15dad68a0bbbdc750f267d28cc5626a3cf1d6`.
Banco isolado: `sentinel_switch_observation_rehearsal_20261216_080704_609`.
Pasta restrita: `E:\Sentinel\PostgreSQL\backups\switch-observation-rehearsal-20261216_080704_609`.
A autoridade permaneceu vazia ao final. Producao nao foi ativada.

## Integracao Opt-in Do Coletor E Das Leituras

As duas flags futuras sao `instance/switch-observation-storage.json` com
`{"backend":"postgresql"}` e `instance/switch-observation-sql-only.json` com
`{"version":1}`. Ausentes: legado preservado. Parciais/invalidas: falha explicita.
Nao criar essas flags durante a preparacao nem durante o ensaio isolado.

A recarga completa do gerenciador captura revisao/estado antes de consultar o
Zabbix e publica com CAS. API vazia/indisponivel nao substitui o inventario SQL
nem solicita fallback XLSX. A verificacao individual captura estado antes da
consulta e publica apenas a identidade alterada. Mudancas concorrentes de outros
switches podem coexistir; mudanca na mesma identidade desde a captura interrompe
a publicacao. Nao reutiliza um token nem confirma uma gravacao sem token.
O modo SQL nao escreve o cache nativo nem enfileira o publicador antigo.

Edicoes manuais de modelo/local/CORE e deteccao de modelo continuam na fronteira
SQL de metadados; nao republicam status antigo apenas para atualizar o modelo.
Entradas `local_only` preservam explicitamente a origem na serializacao nativa.

O relatorio e a projecao normalizada usam a mesma conexao/transacao. A estrutura
regional SQL e lida ali para aplicar as regras exatas de vinculo ja existentes;
nao abre o JSON regional ou resolve credenciais. Preserva o fuso explicito ja
usado na normalizacao, sem converter os horarios textuais do relatorio completo.
Atualizacao individual grava apenas os switches alterados na projecao; carga
completa conserva os locais e atualiza presenca. Antes de confirmar, compara
integralmente a projecao com o relatorio, incluindo observacao/manutencao/alertas.
Uma observacao SQL mais nova preservada pelo upsert antigo nao pode resultar em
commit de relatorio discordante: a conferencia interrompe e reverte ambos.

Publicadores antigos e bootstrap compartilham a trava transacional da autoridade.
Depois de existir a linha primaria, ambos recusam publicar, mesmo sem flags locais.
Antes de 046 existir continuam operando. Isso e uma cerca cooperativa de codigo:
escritores externos devem estar pausados e processos precisam executar a versao
publicada antes do corte. Nao foram criadas roles/permissoes adicionais.

A origem da pagina e do mapa passa a ser SQL no modo selecionado. A pagina nao
usa inventario em memoria, XLSX ou estado operacional como substituto de SQL vazio
ou indisponivel. Projecoes de mapa/notificacoes/estado operacional usam identidade
exata, conferencia de vinculo no SQL e escopo ja aplicado pelo backend. Nao
expandem a lista filtrada. Alias/binding nao confirmado interrompe a projecao.
Manutencao/inatividade atual de exibicao continua sobreposta; metadados manuais
sao aplicados depois da observacao. A consulta de projecao e reutilizada somente
dentro da mesma requisicao e invalidada por publicacao nessa requisicao; nao ha
uma consulta por regional. O leitor opcional antigo fica desabilitado nesse modo.

Testes locais cobrem o gerenciador real com API sintetica, concorrencia por
identidade, erro/ausencia de fonte, rollback da projecao, normalizacao exata,
leitura primaria, isolamento por escopo e preservacao do legado sem flags.
Para conferir a nova projecao em SQL real, o banco isolado anterior pode ser
reutilizado com a mesma copia, sem fazer novo dump/restauracao:

```powershell
& 'C:\Automacao\.venv31410\Scripts\python.exe' -B -X utf8 `
    'C:\Automacao\scripts\database\migrate_switch_observation.py' `
    --source 'E:\Sentinel\PostgreSQL\backups\switch-observation-rehearsal-20261216_080704_609\observacoes-switches.json' `
    --rehearse-db 'sentinel_switch_observation_rehearsal_20261216_080704_609' `
    --expected-digest '45a3d23d83606d67f2b9043771f15dad68a0bbbdc750f267d28cc5626a3cf1d6'
```

Exigir rollback confirmado, autoridade vazia e espelho anterior preservado.
Nao aplicar 046 em producao, reiniciar web ou criar flags por causa deste ensaio.

## Projecao Atomica Conferida No Banco Isolado

O operador publicou a integracao e repetiu somente a transacao revertida no
banco isolado ja restaurado. Confirmou os mesmos 173 switches, digest
`45a3d23d83606d67f2b9043771f15dad68a0bbbdc750f267d28cc5626a3cf1d6`,
rollback confirmado e espelho legado preservado. Nenhum corte foi executado.

## Auditoria Primaria E Cadastros Locais

O worker existente publica revisao, quantidade de registros e horario de
persistencia, sem nomes, IPs, motivos ou alertas. Auditoria consolidada reconhece
o dominio switches em modo primario, mesmo com o leitor do espelho desabilitado.
`audit_switch_reader.py` le apenas flags/status por padrao; `--check-database`
confere explicitamente a autoridade. Falha/status antigo nao confirma zero.
Prontidao nao comprova consulta bem-sucedida ao Zabbix ou conferencia da tela.

No modo SQL, a inicializacao do gerenciador usa o inventario salvo e nao exige
Zabbix disponivel para iniciar a web. Falha de leitura primaria nao escolhe XLSX.
Os jobs de recarga consultam explicitamente a API antes de confirmar sucesso;
jobs individuais/regionais usam o SQL atual. Getters, mapa e alvos de firmware
nao usam inventario antigo em memoria para substituir o SQL. Nao foram migrados
SQLite, jobs ou inventario proprio de firmware.

O cadastro local grava uma entrada `local_only`, sem hostid Zabbix inventado,
com status desconhecido e horario de verificacao ausente. Exige IP valido e
regional ja cadastrada e permitida pelo escopo do usuario. Nao consulta equipamento
apenas para cadastrar. Nomes duplicados conflitam. A exclusao SQL da tela aceita
somente entradas locais autorizadas; switches Zabbix precisam ser removidos na
origem e o inventario recarregado. Ambas as operacoes usam revisao esperada e
projecao atomica, sem editar planilha ou apagar linhas historicas normalizadas.
Recriar um nome local nao recupera status/medicao antiga do registro historico.
Modelo/local/CORE continuam seguindo os metadados manuais existentes.

## Corte Retomavel No Rigel

Depois de publicar este bloco, executar elevado na conta da tarefa web e com
outros escritores pausados:

```powershell
& '.\scripts\database\activate_switch_observation.ps1' `
    -ExpectedDigest '45a3d23d83606d67f2b9043771f15dad68a0bbbdc750f267d28cc5626a3cf1d6' `
    -EnsaioDirectory 'E:\Sentinel\PostgreSQL\backups\switch-observation-rehearsal-20261216_080704_609'
```

Confere a copia do ensaio, faz dump novo restrito, para a web e congela a captura
atual. `CONFIRMAR CARGA` aprova as contagens atuais, que podem mudar com a coleta.
Aplica 046 somente se ausente. Consulta destino antes de gravar e compara o
relatorio integral/revisao 1 antes de criar as duas flags. Retira apenas o JSON
nativo para backup restrito, preserva hash/ACL, reinicia e exige HTTP 200 e SQL
valido. A restauracao do dump novo nao e afirmada pelo corte; o ensaio anterior
ja conferiu a restauracao de seu proprio dump.

Se houver interrupcao, preservar pasta e retorno. `-Retomar` exige o mesmo digest
aprovado e `-BackupDirectory` informado no erro. Confere contexto/copia/SQL antes
de qualquer carga, nunca recarrega linha existente nem restaura JSON automaticamente
apos tentar commit. Revisao maior que 1 bloqueia retomada automatica.
Depois do corte, conferir a tela e uma recarga real, seguida de
`migrate_switch_observation.py --check-database`. Nao repetir a carga inicial.

## Corte E Atualizacoes Confirmados No Rigel

O operador confirmou a ativacao no commit `e5f2fa0`, em 16/12/2026: 173 switches,
163 online e 10 em manutencao declarados, sem identidades invalidas/repetidas.
O conteudo conferiu integralmente com a captura aprovada no corte, revisao 1,
digest `e46ad0b01d8e97bed18fe4958c69ff0d77a7bda91f23d8532a3a034bc7eeed54`.
Backend PostgreSQL exclusivo, HTTP 200 e JSON nativo retirado do caminho operacional.
Pasta restrita: `E:\Sentinel\PostgreSQL\backups\switch-observation-cutover-20261216_084907_796`.
O catalogo do dump novo foi lido; sua restauracao nao foi afirmada pelo corte.

Depois dos comandos Recarregar Inventario do Zabbix e Atualizar Switches, a
auditoria primaria confirmou revisao 176, 173 registros, prontidao verdadeira,
telemetria recente de 2,375 s e nenhum diagnostico. O processo iniciou em
`2026-12-16T11:50:28.112590+00:00`. O operador tambem confirmou que o cache JSON
nativo nao reapareceu. Isso confirma gravacoes posteriores ao corte; nao sao
176 coletas completas ou alteracoes de 176 switches distintos. Atualizacoes
individuais podem gerar revisoes separadas.

Os retornos anteriores ainda na revisao 1 nao confirmavam a conclusao dos jobs.
O retorno final confirmou novas gravacoes; a prontidao nao comprova saude real
de todos os equipamentos nem CRUD local pelo navegador. Cadastro/exclusao local
foram cobertos por testes sinteticos, sem afirmar que o operador os executou.
Nao repetir carga/046, remover flags ou restaurar JSON para seguir a outro dominio.

## Inventario primario nos cards regionais

Com a autoridade SQL ativa, os cards e o detalhe regional selecionam switches
diretamente do agregado e dos vinculos SQL lidos no mesmo snapshot. A selecao
nao usa IDs de um snapshot operacional separado nem tenta adivinhar o vinculo
por aliases. Isso evita conflito ao projetar inventario antigo contra a
autoridade atual. Nomes de exibicao e metadados manuais continuam sendo
aplicados depois da selecao; registros sem vinculo ou fora dos codigos pedidos
nao sao adicionados a tela.

Falhas tipadas de switches ou conectividade nao sao convertidas em uma pagina
de regionais vazia: seguem o tratamento HTTP de indisponibilidade/conflito.
Um teste do caminho completo usa a rota e o template reais, com 52 regionais,
77 servidores e 173 switches SQL, e um inventario operacional antigo recusado.
A correcao e somente de leitura; nao exige carga, reparo de dados ou troca de
backend. Na conferencia real do incidente, os 173 registros e vinculos estavam
consistentes na revisao 351, e o cadastro SQL preservava as 52 regionais.

## Inventario primario no mapa

Depois do corte das VPNs, o operador recebeu HTTP 409 no mapa. A resposta da
API identificou conflito de switches, nao de VPNs. O mapa ainda selecionava
IDs e agrupamentos de seu cache antigo antes de validar o SQL. Um teste com
os dois backends ativos reproduziu a excecao no projetor primario de switches.

O modo SQL agora seleciona switches e seus vinculos do snapshot atual tambem
nas respostas do mapa, fluxo neural e exportacao. Substitui as listas da copia
de resposta, preservando metadados e overlays de manutencao apenas quando a
identidade e o vinculo coincidem. Nao reaproveita IDs ou aliases do cache para
decidir pertencimento. Registros SQL sem vinculo ficam na lista sem regional,
que continua sujeita ao filtro de acesso; switches de regionais fora do escopo
nao sao expostos como registros sem vinculo.

A rota real da API foi testada com cache antigo e ambos os backends ativos.
Falha SQL real continua sendo erro tipado, sem usar inventario local como
substituto. A correcao nao grava no banco ou no cache de origem e nao exige
repetir carga ou mudar flags; apenas publicar codigo e reiniciar a web.
