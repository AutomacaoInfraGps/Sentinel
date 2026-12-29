# Observacoes De Firewalls E Licencas

## Escopo

O proximo dominio e `output/dashboard_firewalls_cache.json`: observacoes de
inventario/disponibilidade, licencas, evidencia anterior, firmware e overlays de
manutencao ja declarados. As tabelas normalizadas e o leitor SQL existentes
continuam como estao. Nenhuma alteracao de equipamento, credencial, coletor,
frequencia, aprovacao, regional ou janela de manutencao esta incluida nesta fase.

## Caminhos Conhecidos

`web_config.listar_firewalls` publica por `_salvar_cache_dashboard('firewalls', ...)`
e a atualizacao automatica de seguranca tambem chama essa rota. Uma coleta de
inventario falha ou vazia preserva a captura anterior, sem substitui-la por zero.
`_aplicar_ultima_licenca_valida` preserva vencimento/dias/data anterior com marca
explicita quando a consulta atual falha. Isso nao confirma validade atual.

A tela, o mapa, notificacoes, consultas/preventivas regionais e helpers de
inventario do FortiManager tambem usam fontes derivadas ou o cache. O caminho
regional ao vivo e distinto do cache completo e nao deve ser fundido na migracao.
Este levantamento nao afirma inventario completo de escritores externos.

## Preparacao Inativa

A 045 prepara `operacional.firewall_observation_runtime`, documento completo com
revisao e horarios de persistencia. Reutiliza os papeis existentes, nega PUBLIC,
reader/api, nao concede DELETE e nao altera tabelas normalizadas. Nao aplicar
essa DDL na producao nesta etapa.

`firewall_observation_repository` valida envelope e campos conhecidos, inclusive
licencas, firmware e datas formatadas, sem descartar campos extras. Preserva
textos, tipos numericos, null, ausencia de campos e ordem das listas. Bloqueia
campos desconhecidos/credenciais estruturadas, seriais duplicados sem fusao,
regional do registro divergente do agrupamento, NaN/Infinity e tipos invalidos.
URLs de firmware ficam limitadas ao HTTPS de documentacao Fortinet usado pelo
coletor, sem credenciais, query assinada ou protocolo executavel.
Nao recalcula licencas, manutencao, disponibilidade, firmware ou fuso horario.
Datas declaradas nao sao substituidas pelo horario de gravacao SQL.

A inicializacao e unica; mudanca de origem reverte a transacao. Atualizacoes
usam revisao esperada (CAS). Falha de commit nao confirma sucesso nem permite
retry automatico. O payload e restrito e pode conter motivos/detalhes internos;
nao e cofre de senhas e nao deve receber novas credenciais de autenticacao.

`firewall_observation_storage` prepara a fronteira opt-in futura. `begin(path)`
captura revisao e estado anterior da mesma leitura SQL antes da coleta;
`publish(path, payload, token)` consome o token uma vez. Conflito, caminho/mode
alterado ou SQL indisponivel nao gera JSON de fallback. Sem flags, permanece
legado e nao conecta ao SQL. Nenhum consumidor foi ligado a essa camada ainda.
As futuras flags seriam `instance/firewall-observation-storage.json` e
`instance/firewall-observation-sql-only.json`; NAO cria-las manualmente.

## Simulacao Completa

```powershell
& 'C:\Automacao\.venv31410\Scripts\python.exe' -B -X utf8 `
    'C:\Automacao\scripts\database\audit_firewall_observation_source.py'
```

Le apenas a fonte selecionada, com tamanho limitado e recusa de chaves duplicadas.
Exige publicacao declarada `success: true`, nao necessariamente equipamentos ou
licencas saudaveis. Saida agrega contagens e tipos de evidencia; nao publica
nomes, seriais, IPs, motivos, URLs ou credenciais. O digest cobre o documento
inteiro, incluindo ordem e evidencia anterior, sem converter datas.

`projecao_legada` reutiliza a auditoria existente do formato normalizado, mas
nao confere seu conteudo no banco. Uma data invalida pode ser preservada como
declaracao textual e continuar sinalizada nessa secao; nao e convertida para
valor presumido. A simulacao completa nao comprova sincronizacao SQL ou vinculos.
Campo desconhecido bloqueia a simulacao, informa somente a quantidade por nivel
e nao retorna digest. Fonte alterada durante a leitura tambem nao e confirmada.

O comando nao importa o aplicativo, abre DPAPI, conecta ao banco ou aos equipamentos,
grava arquivos ou troca backend. `--allow-empty` so permite simular explicitamente
um inventario vazio com sucesso declarado; nao autoriza apagar dados reais.

## Etapas Seguintes

Conferir a captura real do Rigel e integrar os consumidores/publicador, preservando
evidencias e restricoes de escopo. Fechar escritores concorrentes do espelho,
auditoria primaria, ensaio isolado e corte retomavel com backup, como nos dominios
anteriores. Nao reiniciar web nem repetir migracoes concluidas por esta preparacao.

## Captura Do Rigel Conferida

O operador confirmou a simulacao no commit `6f6076b0`: 49 regionais, 49 firewalls,
49 licencas e nenhum campo desconhecido/serial duplicado. Foram declarados
46 online, 2 offline e 1 em manutencao; 47 vencimentos com instante e 2 ausentes,
com 2 licencas indisponiveis e 49 avaliacoes de firmware presentes. Coletas e
publicacao sem fuso foram preservadas; datas da ultima coleta valida estavam
ausentes nas 49 licencas. Nenhum estado foi convertido ou inferido. Digest:
`e78aea0e747063c3fc2215103d2877d1d4b4003bcd4fcb0d226c5267238887ac`.

## Integracao Inicial Opt-in

A coleta completa captura `Publication.previous` e revisao antes de consultar
o FortiManager. Usa esse estado SQL para recuperar licencas anteriores, publica
com CAS e nao enfileira o espelho legado no modo primario. Falha global de coleta
preserva a autoridade anterior; falha SQL propaga erro, sem relatorio vazio.
Sem flags, permanece o JSON com escrita atomica e enfileiramento legado.

O carregador comum, os leitores de identidade do FortiManager e a origem do
mapa passam a ler a autoridade primaria quando selecionada. A tela primaria
ignora resumo operacional derivado e apresenta a ultima publicacao SQL mesmo
fora do TTL legado, sem disparar coleta apenas por navegar. O horario continua
visivel, nao e substituido pela hora de leitura. A coleta exige atualizacao
explicita ou o agendamento existente. Campos de manutencao/validade continuam
sob as regras existentes. Prevencao regional nao recorre ao equipamento quando
o SQL primario confirmou ausencia. O leitor opcional do espelho e desabilitado.

O corte usa o script retomavel descrito abaixo, depois do ensaio aprovado.
Nenhum provisionamento de credencial ou mudanca de papel e necessario.

## Carga E Ensaio Isolado

`migrate_firewall_observation.py` simula por padrao. `--check-database` confere
somente a autoridade SQL, sem exigir JSON; `--verify-source` compara integralmente
uma copia explicita. A carga real foi preparada, mas nao deve ser executada
agora: nao ativa backend e exige origem canonica, digest, web parada e confirmacao
de outros escritores pausados/conta Windows. Resultado incerto exige conferencia.

`rehearse_firewall_observation.ps1` cria pasta restrita antes de congelar o cache,
imprime a simulacao agregada e pede `ENSAIAR`. O operador revisa a captura atual,
que pode diferir do digest anterior por causa de uma coleta legitima.
Depois faz dump novo, restaura ownership/grants no banco isolado e aplica 045
somente nele. A conexao de ensaio exige nome isolado, conta e porta previstos,
rejeita autocommit e executa rollback/close mesmo com erro.

Confere autoridade inicialmente e finalmente vazia e compara em privado as
tabelas `regionais`, `firewalls`, `licencas_firewall` e `sincronizacoes` antes e
depois, sem exportar seus dados. Banco/copia sao mantidos para conferencia.
Producao recebe somente preflight e backup; a web e os escritores nao sao parados.
Nao repetir automaticamente se houver falha nem enviar JSON bruto ou senhas.

## Projecao Atomica E Leitura Primaria

A inicializacao e cada publicacao CAS gravam o documento completo, inventario
normalizado, licencas e marcador na mesma transacao. Reutilizam a conversao de
datas ja configurada no espelho normalizado; datas textuais do documento bruto
permanecem intactas. Uma projecao antiga, falha de licenca, contagem divergente
ou falha de commit impede confirmar o novo relatorio. IDs de firewalls existentes
e vinculos por serial permanecem preservados pelo upsert existente.

Escritores legados e autoridade usam a mesma trava transacional antes das travas
de tabelas, em READ COMMITTED. Apos existir a linha primaria, sincronizacao e
importador antigos recusam gravar, mesmo sem flags locais. O importador vazio
continua recusando dados preexistentes. Nao ha alteracao de roles ou triggers.

Mapa, fluxo neural, notificacoes e estado operacional reconsultam a autoridade
para atualizar os registros ja limitados pelo escopo do usuario, usando regional
e serial exatos. Nao inferem vinculos por nome/IP. Registros sem correspondencia
nao sao reaproveitados como observacao atual. Manutencao/inatividade de exibicao
permanece sobreposta. O mapa consulta uma vez por lote regional; nao uma vez por
regional. A inclusao de novos registros nos resumos ainda depende da montagem
normal desses resumos. Falha SQL primaria propaga indisponibilidade.

O worker existente publica apenas contagens/revisao/horario de persistencia.
`audit_firewall_reader.py` e o dominio `firewalls` da auditoria consolidada
reconhecem esse status primario. Por padrao nao consultam SQL; a opcao
`--check-database` confere a autoridade sem JSON. Indisponibilidade produz
contagens desconhecidas, nunca zero confirmado. Prontidao nao comprova saude
real, coleta bem-sucedida ou conferencia pelo navegador.

## Ativacao Retomavel No Rigel

O ensaio aprovado pelo operador em 15/12/2026 manteve a autoridade isolada vazia
apos rollback: `sentinel_firewall_observation_rehearsal_20261215_164303_798`.
A copia restrita fica em
`E:\Sentinel\PostgreSQL\backups\firewall-observation-rehearsal-20261215_164303_798`.
Digest aprovado: `e78aea0e747063c3fc2215103d2877d1d4b4003bcd4fcb0d226c5267238887ac`.

Depois de publicar este bloco, executar no Rigel elevado, na conta da tarefa web,
com outros escritores pausados:

```powershell
& '.\scripts\database\activate_firewall_observation.ps1' `
    -ExpectedDigest 'e78aea0e747063c3fc2215103d2877d1d4b4003bcd4fcb0d226c5267238887ac' `
    -EnsaioDirectory 'E:\Sentinel\PostgreSQL\backups\firewall-observation-rehearsal-20261215_164303_798'
```

O script confere o ensaio, cria backup novo restrito, desabilita a tarefa e para
a web antes de congelar a captura atual. Uma coleta legitima pode mudar o digest:
`CONFIRMAR CARGA` aprova explicitamente as contagens da captura congelada. Aplica
045 somente se ausente, consulta destino antes de carregar e compara documento
integral/revisao 1 antes das flags SQL. Retira apenas o JSON canonico para a pasta
restrita, preservando hash e ACL, reinicia e exige HTTP 200/conferencia SQL.

Em falha, preservar retorno/pasta e nao repetir carga. `-Retomar` com
`-BackupDirectory` informado pelo script valida contexto, captura e SQL antes de
qualquer carga. Linha existente nao e recarregada; revisao posterior a 1 impede
retomada automatica. Nao restaura JSON automaticamente depois de tentar commit.
O dump novo tem catalogo conferido; sua restauracao nao e afirmada pelo corte.
Depois do sucesso, conferir tela e uma atualizacao real, preservando dados
anteriores quando o inventario remoto estiver indisponivel ou vier vazio.

## Corte E Atualizacao Real Confirmados Em 16/12/2026

O operador confirmou o corte com HTTP 200, backend exclusivo e conferencia
integral dos 49 firewalls/49 licencas na revisao 1. Digest da captura do corte:
`7205c2588c250d6b536c39b2872dfea0902d9146747e222187924cff020637eb`.
Pasta restrita: `E:\Sentinel\PostgreSQL\backups\firewall-observation-cutover-20261216_074441_526`.
O dump novo teve catalogo conferido; sua restauracao nao foi afirmada.

Depois de clicar Atualizar na tela, uma nova conferencia somente leitura
confirmou revisao 2 e digest
`8566ae9b3874c6d5ee8fdd37f492b2b181f6edcd146dd0f1bd6896944b67a899`,
sem ler o JSON. Foram preservados 49 firewalls/49 licencas; a captura declarou
44 online, 4 offline, 1 em manutencao, 4 licencas indisponiveis e 2 com dados
anteriores. Datas da ultima coleta valida estavam presentes nessas 2 licencas.
Essa evidencia confirma a gravacao real da tela no SQL; nao comprova saude de
todos os equipamentos nem transforma observacao indisponivel em valida.
Nao repetir carga/DDL nem remover flags para seguir a outros dominios.

Antes do corte, apos reinicio do Rigel as 00:32, o servico especifico
`postgresql-sentinel-18` foi encontrado parado/Manual. O operador confirmou
depois Running/Automatic e conexoes aceitas em 127.0.0.1:5433. O servico Aegis
e outro cluster e nao foi alterado. A configuracao automatica foi conferida;
um novo teste de reboot ainda nao foi realizado por esta etapa.

## Atualizacao Automatica E Alertas Do Mapa (28/12/2026)

Corrigida a leitura primaria que retornava o documento SQL sem verificar o
`ttl_seconds` solicitado pelo ciclo automatico. Isso fazia o ciclo reutilizar
uma coleta antiga indefinidamente, ate uma atualizacao manual. Agora o ciclo
consulta novamente o FortiManager quando o documento ultrapassa quatro minutos.
Datas ausentes, invalidas ou futuras tambem exigem uma nova coleta. A leitura
sem TTL continua exibindo a ultima observacao conhecida; falhas SQL nao usam JSON.

O navegador consulta o mapa a cada minuto. O cache geral vence em cinco minutos
por padrao (`MAPA_MONITORAMENTO_TTL_SECONDS`); uma requisicao com cache vencido
inicia a atualizacao das fontes em segundo plano. Alem desse prazo geral, a
idade da ultima coleta confirmada dos firewalls no PostgreSQL e conferida em
cada leitura com cache recente. Passados quatro minutos, a proxima leitura
inicia o mesmo ciclo sequencial, mesmo que o cache geral tenha sido renovado por
outra fonte. Nao e necessario reduzir o cache geral para acionar essa coleta.

A ordem permanece links, switches, UniFi e firewalls, com a trava existente
entre ciclos. Uma leitura durante o ciclo reutiliza o estado confirmado e nao
cria outro ciclo simultaneo. A consulta aos firewalls so e repetida se o seu
documento ainda estiver vencido quando chegar a vez dessa fonte. A leitura HTTP
com cache existente nao aguarda essas consultas aos equipamentos. O documento
SQL lido para decidir o vencimento e compartilhado com a projecao da mesma
requisicao, sem acrescentar outra consulta SQL de firewalls por esse motivo.

Quatro minutos e a validade alvo, nao um limite garantido de deteccao: somam-se
ate a proxima leitura da tela (um minuto), o tempo das fontes anteriores e a
consulta ao FortiManager. Esses intervalos nao constituem um agendamento
independente do acesso ao mapa. Com o mapa aberto, as leituras continuam
acionando a atualizacao automaticamente.
O relogio LIVE da tela nao e o horario de consulta dos equipamentos.

A projecao de firewalls SQL tambem passa a sinalizar mudancas ao mapa, que
recalcula alertas e totais da resposta restrita ao usuario mesmo quando nenhum
outro dominio mudou. Manutencao/inatividade continuam sobrepostas. O cache de
origem e seu horario permanecem intactos; projetar dados nao inicia uma coleta.

Regressoes locais cobrem validade do documento, acionamento com coleta de mais
de quatro minutos e cache geral recente, resposta sem coleta sincrona,
reutilizacao de ciclo em andamento, ordem sequencial, reutilizacao do documento
recente, transicoes de disponibilidade e manutencao, sem equipamento ou
PostgreSQL real. A verificacao
da coleta automatica no Rigel permanece necessaria apos atualizar e reiniciar
somente a web. Nao repetir migracao, carga ou DDL para aplicar esta correcao.

Na leitura primaria do mapa, a lista de dispositivos de cada regional permitida
vem integralmente da publicacao SQL. A lista antiga do cache nao limita a
inclusao de um firewall novo ou antes ausente. Dispositivos removidos da
publicacao deixam a resposta. A sobreposicao de manutencao existente so e
reutilizada para o mesmo serial na mesma regional; nao passa a um substituto.
Leitores de concordancia de outras telas mantem seu comportamento anterior.

`scripts/database/audit_firewall_map_membership.py --regional REG_PRAIA_GRANDE`
compara contagens SQL e cache armazenado, indicando ausencia de dispositivos e
manutencao declarada no cache. Nao consulta equipamentos ou manutencoes atuais,
nao grava dados e nao comprova a resposta HTTP efetiva. Nao exporta seriais,
nomes ou IPs. A confirmacao visual apos reiniciar a web continua necessaria.
