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

## Proxima Etapa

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

Nao aplicar 044 na producao ainda: faltam integrar consumidores/publicadores,
ensaiar e ativar com backup. Publicar este codigo nao troca a fonte atual.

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

Nao ativar ainda. Permanecem para a etapa de corte: carga/conferencia SQL,
ensaio isolado com rollback, bloqueio transacional de escritores legados,
telemetria/auditoria primaria e verificacao dos tratamentos externos do mapa e
notificacoes para nao anunciar ausencia de alertas quando o dominio falhar.
A lista de caminhos acima nao afirma inventario completo de escritores externos.
