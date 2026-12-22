# Observacoes Do Monitor De Admins

## Estado Atual

A baseline aprovada ja tem autoridade SQL propria (041). O resultado observado
pelo Monitor de Admins ainda usa `output/dashboard_admins_cache.json`, com
espelho operacional 016/017 e leitor opcional. Baseline e observacao nao sao a
mesma fonte: uma conta coletada nunca se torna aprovada por ser importada.

O caminho conhecido de escrita e `web_config.listar_admin_logins`, que chama
`_salvar_cache_dashboard('admins', ...)`. A atualizacao automatica de seguranca
tambem chama essa rota com `return_data=True`. A leitura anterior sustenta a
reconciliacao de contas; nao e apenas um cache descartavel de apresentacao.
Mapa/notificacoes, leitor SQL e publicador do espelho tambem precisam de adaptacao
antes da retirada do arquivo. Este levantamento nao afirma inventario completo
de todos os escritores externos.

## Regras A Preservar

- FGT: remocao so confirmada apos duas coletas validas consecutivas. Falha
  preserva contas anteriores e interrompe a sequencia de remocoes pendentes.
- FAZ: visibilidade incompleta preserva o conhecimento anterior; somente contas
  API visiveis nao comprovam exclusao das contas locais.
- FMG: ausencia de `consulta_valida` nao significa consulta atual bem-sucedida.
- `admins`, `novos`, `removidos` e `remocoes_pendentes` sao listas distintas.
  Nao normalizar/fundir contas nem transformar estados atuais em historico.
- Datas sem fuso permanecem textuais; nao atribuir fuso por conta da captura.
- `admin_eventos` precisa ser preservado, mas nao constitui trilha completa.
- Falha SQL no futuro modo exclusivo deve ser explicita, sem fallback JSON,
  aprovacao automatica ou substituicao do ultimo resultado por listas vazias.

## Auditoria Inicial

```powershell
& 'C:\Automacao\.venv31410\Scripts\python.exe' -B -X utf8 `
    'C:\Automacao\scripts\database\audit_admin_observation_source.py'
```

Somente leitura do arquivo selecionado. Nao importa o aplicativo, consulta SQL,
abre baseline, acessa DPAPI, executa coleta ou altera arquivos/configuracao.
Exibe contagens, tipos fixos e situacoes de listas/indicadores/datas; nunca
chaves de dispositivos, nomes, contas, motivos, eventos brutos ou segredos.
Campos desconhecidos sao contados, sem imprimir seus nomes ou descarta-los.
O modo padrao nao calcula digest: campos desconhecidos e dados de eventos
precisam de validacao especifica antes de definir uma carga.

Codigo zero confirma que o arquivo foi lido, possui envelope reconhecido e nao
mudou entre as duas leituras; nao confirma prontidao para carga. Listas invalidas,
indicadores contraditorios ou campos desconhecidos permanecem no relatorio para
revisao. Nao ha snapshot atomico entre essas leituras e o coletor.

## Sequencia Da Migracao

Revisar o resultado agregado do Rigel; preparar autoridade SQL transacional com
revisao, adaptar reconciliacao/leitores/publicadores e cobrir falhas de coleta,
concorrencia e commit. Somente depois fazer ensaio isolado e ativacao com backup.
Nao parar a web, aplicar DDL ou apagar JSON nesta etapa. Nenhuma nova credencial,
usuario PostgreSQL ou chave de recuperacao e necessaria para esta auditoria.

## Auditoria Do Rigel Em 15/12/2026

O retorno do operador confirmou 52 dispositivos (50 FGT, 1 FMG e 1 FAZ),
220 entradas de contas observadas, zero novos/removidos/remocoes pendentes e
3 eventos declarados. Nao foram encontrados dispositivos/listas invalidos,
campos extras ou indicadores contraditorios. 49 consultas estavam declaradas
validas, 2 invalidas e 1 sem indicador. Publicacao e 49 ultimas coletas validas
nao possuem fuso; 3 ultimas coletas validas estao ausentes. Uma lista de contas
permanece sem consulta valida declarada. Nao reclassificar esses dados como
uma nova consulta bem-sucedida, exclusao de contas ou aprovacao.

## Repositorio Preparado, Ainda Inativo

`services/admin_observation_repository.py` prepara uma autoridade privada para
o documento inteiro: estado dos dispositivos, contas, listas de reconciliacao,
indicadores, datas textuais, totais declarados e eventos. Nao recalcula totais,
nao normaliza contas, nao ordena listas e nao completa campos ausentes.
Campos desconhecidos, credenciais estruturadas e indicadores contraditorios
bloqueiam a validacao; nada e descartado para fazer a carga passar.

A 044 cria somente `operacional.admin_observation_runtime`, com uma linha,
revisao e horarios de persistencia separados das datas de coleta. Reutiliza
`sentinel_owner`/`sentinel_collector`; nao concede acesso a PUBLIC, reader ou api,
nao concede DELETE e nao altera a baseline 041 nem as tabelas do espelho 016/017.
O repositorio confirma retorno integral e commit, verifica a origem antes do
commit inicial e usa revisao esperada para rejeitar sobrescrita concorrente.
Falha de commit exige conferencia, nunca repeticao automatica.

A simulacao completa, ainda sem SQL, e:

```powershell
& 'C:\Automacao\.venv31410\Scripts\python.exe' -B -X utf8 `
    'C:\Automacao\scripts\database\audit_admin_observation_source.py' --simulate
```

Esse modo valida tambem o formato de eventos produzido por `get_admin_events`
e calcula digest canonico do documento completo. Preserva timestamps numericos
ou textuais dos eventos sem conversao. O digest muda quando qualquer valor ou
ordem de lista muda; nao e horario de coleta, identidade global ou historico.
O documento inclui motivos e mensagens de eventos restritos: nao exportar o
conteudo bruto nem tratar esse armazenamento como cofre de senhas. Nenhuma
credencial de autenticacao deve ser adicionada a esse documento. A saida e
somente agregada; a baseline e o cofre nao sao abertos. `--allow-empty` exige
`--simulate` e so autoriza simular um cadastro explicitamente vazio.

Na preparacao inicial, a 044 nao devia ser aplicada na producao. As etapas
posteriores de integracao, ensaio e corte estao descritas abaixo. Publicar
o codigo sozinho nao troca a fonte; usar somente o corte controlado para ativar.

## Simulacao Completa Confirmada E Fronteira De Armazenamento

O operador executou `--simulate` no Rigel apos publicar `28dac6c9` e confirmou
o digest `c446e5839e6f3ad6252e945e31d1aa7df09209ce0cb3a1a7974c17530164791b`,
com 52 dispositivos, 220 contas e 3 eventos. Nao houve acesso SQL, carga,
normalizacao de contas ou alteracao da fonte. O digest e dessa captura;
uma coleta posterior pode alterar o documento e exige nova conferencia.

`services/admin_observation_storage.py` prepara a fronteira opt-in. As duas
flags futuras, ainda NAO criadas nesta etapa, sao:

- `instance/admin-observation-storage.json`: `{"backend":"postgresql"}`.
- `instance/admin-observation-sql-only.json`: `{"version":1}`.

Flags parciais, invalidas ou fora do Rigel de producao falham explicitamente,
sem recorrer ao JSON. Sem flags, a fronteira permanece legada e nao acessa SQL.
O caminho SQL permitido e somente o cache canonico do Monitor de Admins.

`begin(path)` deve ser chamado ANTES da coleta e devolve a revisao e o estado
anterior da mesma leitura SQL. A reconciliacao deve usar `previous` desse token,
incluindo as remocoes pendentes. Ler outro snapshot antes ou depois pode quebrar
a sequencia de confirmacao de remocoes. Nao basta obter a revisao depois da coleta.

`publish(path, payload, token)` consome o token uma unica vez e publica com CAS.
Coleta concorrente, mudanca de backend/caminho ou commit incerto nao provoca
retry nem escrita JSON. A leitura SQL retorna tambem o horario de persistencia,
que nao substitui `atualizado_em` nem `ultima_coleta_valida` declarados na fonte.
O ramo legado usa substituicao atomica do JSON, sem mudar as regras de coleta.

A publicacao inicial dessa camada ainda nao a ligava ao web, mapa/notificacoes
ou worker do espelho. A integracao posterior esta descrita abaixo. Nao criar
flags, parar a web, rodar nova simulacao no Rigel ou aplicar DDL por causa
desta preparacao.

## Integracao Dos Consumidores Conhecidos

A implementacao seguinte conecta o caminho conhecido `listar_admin_logins`
ao token de publicacao, antes de qualquer consulta ao FMG/FGT/FAZ. No modo SQL,
usa o estado anterior do token para reconciliar as contas e remocoes pendentes;
os dois caminhos de gravacao (atualizacao automatica e tela) passam esse token
para `_salvar_cache_dashboard`. Uma chamada sem token nao grava no modo SQL.
Falha ou conflito de commit propaga erro, sem anunciar atualizacao confirmada.

`_carregar_cache_dashboard('admins')` e o carregamento de admins do mapa passam
a ler a autoridade no modo exclusivo. O leitor opcional anterior nao reprojeta
esse payload nem substitui a baseline. Erros SQL/configuracao saem antes dos
tratamentos legados que retornavam cache vazio. O contrato HTTP e 409 para
conflito, 400 para payload invalido e 503 para indisponibilidade, sem dados brutos.
No modo primario, invalidar cache apos aprovar conta nao apaga a reconciliacao;
as rotas de aprovacao ja redirecionam para `refresh=1`.

O publicador do espelho 016/017 e o leitor opcional recusam o modo primario
antes de ler os JSONs ou conectar ao SQL antigo. As regras de duas coletas FGT,
interrupcao por falha e preservacao FAZ continuam sendo as existentes; testes
executam a rota real extraida por AST com dispositivos e banco sinteticos.
Nenhum teste consulta equipamentos ou importa o aplicativo de producao.

Ao concluir essa integracao inicial, ainda faltavam carga/conferencia SQL,
ensaio isolado com rollback, bloqueio transacional, telemetria e tratamentos
externos do mapa/notificacoes. Essas etapas sao descritas nas secoes seguintes.
A lista de caminhos acima nao afirma inventario completo de escritores externos.

## Carga Preparada E Ensaio Isolado

`scripts/database/migrate_admin_observation.py` reutiliza a simulacao completa
por padrao. `--check-database` le somente a autoridade SQL; nao exige o JSON
quando `--verify-source` nao for solicitado. A verificacao com origem compara
o documento inteiro, incluindo listas, indicadores, motivos e eventos.

`--rehearse-db` aceita somente nomes
`sentinel_admin_observation_rehearsal_YYYYMMDD_HHMMSS_mmm`. A conexao valida
database, conta `sentinel_collector` e porta; rejeita autocommit e sempre chama
rollback e close, mesmo com erro. Confere autoridade inicialmente vazia,
executa a carga integral, verifica que voltou a ficar vazia e compara em privado
o espelho 016/017 e a autoridade de baseline 041 antes/depois. Nenhum conteudo
dessas tabelas e exportado no retorno.

O caminho de carga real `--apply` foi preparado, mas NAO deve ser executado
nesta etapa. Exige digest, origem canonica, web parada, confirmacao de escritores
externos e conta de execucao. Nao cria flags nem ativa backend. Qualquer retorno
incerto exige conferencia SQL, nunca repeticao automatica. A ativacao exclusiva
so deve ocorrer pelo script de corte retomavel descrito ao final deste documento.

O operador executa somente:

```powershell
& 'C:\Automacao\scripts\database\rehearse_admin_observation.ps1'
```

O script exige Rigel/producao e a mesma identidade Windows da tarefa web. Cria
pasta restrita antes de copiar o cache; imprime somente a simulacao agregada e
pede `ENSAIAR`. Com `-ExpectedDigest`, exige igualdade com a captura congelada;
sem esse argumento, o operador revisa a captura atual e confirma antes do backup
e criacao do banco. Isso evita exigir que um cache vivo mantenha o digest antigo.

Depois faz backup novo, confere o catalogo, cria banco isolado sem acesso PUBLIC,
restaura dados, ownership e permissoes, aplica 044 somente nele e executa o ensaio
com rollback. Banco e pasta sao mantidos para conferencia. A restauracao desse
dump e efetivamente testada nesse banco; isso nao equivale a recuperacao integral
do host ou das credenciais DPAPI. Web e escritores nao sao parados; o banco de
producao recebe somente leituras para preflight e backup, nao carga ou DDL.

Nao repetir o ensaio automaticamente se houver erro. Enviar somente etapa e
retorno agregado; nao enviar JSON bruto, eventos, nomes de contas ou senhas.

## Ensaio Confirmado No Rigel

Em 15/12/2026, apos publicar `02e800a3`, o operador confirmou o ensaio com
52 dispositivos, 220 contas e 3 eventos, digest
`c446e5839e6f3ad6252e945e31d1aa7df09209ce0cb3a1a7974c17530164791b`.
O retorno confirmou rollback, autoridade isolada vazia e espelho/baseline
preservados. Banco mantido:
`sentinel_admin_observation_rehearsal_20261215_153323_652`.
Pasta restrita:
`E:\Sentinel\PostgreSQL\backups\admin-observation-rehearsal-20261215_153323_652`.
Nenhuma ativacao, parada de web ou nova consulta de equipamentos ocorreu.
Nao repetir o ensaio por causa das alteracoes abaixo.

## Indisponibilidade E Auditoria Primaria

O worker existente do `admin_reader` passa a conferir a autoridade primaria
quando selecionada e publica `persistencia_sql_preparada` no mesmo status.
Nao cria worker adicional nem registra contas, nomes, motivos ou eventos brutos.
Publica somente revisao, horario de persistencia e contagens de dispositivos,
contas, eventos e situacoes da consulta. Falha ou flags invalidas limpam essas
contagens para null; nao reutilizam o espelho como resultado primario.

`audit_admin_reader.py` seleciona automaticamente a auditoria primaria. Sem
argumentos, le somente configuracao e telemetria, sem SQL. `--check-database`
confere diretamente a autoridade sem ler o JSON ou a baseline. Falha explicita
no SQL invalida a prontidao dessa consulta, mesmo com status anterior recente.
`audit_readers.py` reconhece o modo no dominio existente `monitor_admins`, sem
alterar o total de 17 leitores. Exige contagens inteiras coerentes, revisao,
horarios com fuso e status recente; prontidao nao comprova coleta, aprovacao
ou interacao no navegador.

Na resposta do mapa, os admins sao reprojectados do SQL apos o filtro de escopo,
usando o resolvedor regional existente e somente as regionais permitidas.
Cache derivado antigo nao fornece as observacoes de admins no modo exclusivo.
Consulta declarada indisponivel aparece como desconhecida, nao online. Falha SQL
propaga erro antes do ramo que devolveria cache antigo como resposta valida.

Nas notificacoes, a leitura primaria ocorre antes do cache operacional. Os
registros regionais ja filtrados por escopo recebem o estado SQL somente com
correspondencia exata e unica de nome/chave; ausencia ou ambiguidade fica
desconhecida, sem inventar vinculos ou exclusoes. A consulta de divergencias
centrais permanece restrita ao operador. Os retornos nao incluem listas de contas.
A API de estado operacional usa a mesma projecao apos o filtro de escopo e
tambem recusa leitura SQL indisponivel antes de carregar o resumo derivado.

Esta preparacao nao ativa o backend. O bloqueio transacional e o corte retomavel
estao descritos abaixo, com backup atual, conferencia SQL e retirada restrita
do JSON. Nao criar flags
manualmente ou repetir a carga de ensaio na producao.

## Bloqueio Transacional Dos Escritores Legados

`admin_observation_write_guard` reutiliza a trava `(0x41444D01, 16)` da baseline
e dos importadores de admins. Inicializacao e atualizacao primarias adquirem
essa trava em READ COMMITTED. O bootstrap 016 e o publicador 017, com a mesma
trava ja adquirida, consultam a existencia da linha primaria ANTES de tocar
nas tabelas antigas. Uma autoridade inicializada bloqueia esses escritores,
mesmo que as flags ainda nao existam ou um processo tenha capturado o JSON antes
do corte. Trava ocupada ou resposta incoerente aborta sem retry automatico.
Nao muda os grants, nao altera a baseline e nao requer uma nova migracao SQL.

O retorno do ensaio passa a indicar `baseline_acessada: true`, pois a comparacao
privada inclui leitura da 041; `baseline_modificada` continua false. O retorno
anterior herdava o indicador false da simulacao, embora ja conferisse a baseline
em SQL. Essa correcao do indicador nao exige repetir o ensaio aprovado.

## Ativacao Retomavel

`activate_admin_observation.ps1` exige PowerShell elevado na mesma conta Windows
da tarefa web, ensaio aprovado, digest e confirmacao de escritores externos
pausados. O digest fornecido identifica a captura do ENSAIO aprovado; a captura
ATUAL e congelada somente depois de desabilitar/parar a web e confirmar a parada.
O operador revisa as novas contagens e digita `CONFIRMAR CARGA` antes de carregar.
Assim, uma coleta legitima posterior ao ensaio nao exige repeticao do ensaio.

O script cria backup novo em pasta restrita, preserva a captura congelada e
registra origem canonica, digest atual, digest do ensaio e SHA256 do arquivo.
Aplica 044 somente se ausente, confere destino vazio antes da carga e compara
integralmente SQL e captura antes das flags. Nao carrega baseline, nao executa
coleta e nao muda a conta Windows da aplicacao. A copia SQL primaria e a mesma
que a reconciliacao futura usara; listas pendentes nao sao zeradas no corte.

Depois de selecionar SQL exclusivo, move apenas o cache canonico de admins para
a pasta restrita, valida o hash e aplica ACL explicita. Nao usa exclusao recursiva
nem restaura JSON automaticamente. Inicia a tarefa web e exige HTTP 200 e uma
conferencia SQL final. O dump novo tem catalogo conferido, nao restauracao testada;
o teste de restauracao aprovado foi o do ensaio anterior, com seu proprio dump.

`-Retomar -BackupDirectory <pasta-do-corte>` exige o mesmo digest do ensaio e
confere contexto, captura, SHA, origem/arquivo retirado, schema e SQL antes de
prosseguir. Carga ja presente nao e repetida. Revisao acima de 1 ou divergencia
com a captura interrompe para conferencia, sem sobrescrita. Flags parciais so sao
aceitas com o conteudo exato esperado. Antes de qualquer tentativa de carga,
uma falha solicita reinicio legado; depois de tentativa de carga, mantem
escritores parados ate conferencia. Depois da selecao SQL, preserva as flags.

Nao executar o comando novamente como uma nova ativacao depois de uma falha.
Guardar a etapa e a pasta informadas, sem publicar arquivos brutos ou senhas.
A conclusao do corte ainda exige verificar a tela e uma coleta real no SQL.
