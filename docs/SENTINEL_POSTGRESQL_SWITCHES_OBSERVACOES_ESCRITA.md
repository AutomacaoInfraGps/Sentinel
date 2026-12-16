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

O backend e opt-in e permanece desativado ate o corte proprio. Antes do corte
faltam a auditoria primaria/telemetria, a revisao dos caminhos de cadastro/exclusao
local e o roteiro de ativacao retomavel. Nao aplicar 046 manualmente em producao
nem usar o repositorio como atalho de carga.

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
leitura, sem precisar do JSON. `--rehearse-db` e o unico modo de escrita e sempre
reverte. `--apply` nao esta disponivel nesta preparacao. Nenhuma flag, web,
credencial, coleta ou job e alterado. Falha exige conferir a etapa/retorno sem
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
