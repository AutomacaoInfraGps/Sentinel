# Estado de notificacoes por usuario

## Escopo e evidencia

A auditoria recebida do Rigel em 10/12/2026 as 18:18:21 UTC encontrou 9 usuarios,
5.163 marcas vistas e 1.198 dispensadas. Nao houve listas invalidas, duplicadas
ou acima de 2.000 itens por usuario/tipo. Ha 738 marcas nas duas listas do
mesmo usuario e 865 IDs compartilhados entre usuarios. Esses conjuntos nao
devem ser fundidos nem interpretados como duplicidade global.

Os 9 horarios de visualizacao e os 4 de limpeza existentes sao textos sem
fuso. Outros 5 horarios de limpeza estao ausentes. A auditoria nao comprova
historico de eventos, horario por marca, ator distinto da chave de usuario ou
resolucao de alertas. Alertas persistentes continuam independentes das marcas.

## Modelo proposto

`033_notification_user_state.sql` cria tres tabelas restritas:

- `fontes_estado_notificacoes`: fonte unica e hashes da copia revisada.
- `usuarios_estado_notificacoes`: identidade exata, flags de presenca dos
  campos e horarios originais em texto, sem conversao ou fuso presumido.
- `marcas_estado_notificacoes`: usuario, tipo (vista/dispensada), posicao na
  lista e ID textual original. Nao restringe IDs ao formato hexadecimal.

Identidades usam collation C, sem normalizacao de caixa. PK e unicidade
incluem usuario e tipo; o mesmo ID pode existir em ambos os tipos e usuarios.
Ausencia de lista nao vira lista explicitamente vazia; ausencia de horario
nao vira horario de importacao. `importado_em` e apenas metadado SQL.

Sem grants para `sentinel_api`, `sentinel_reader` ou PUBLIC. O papel separado
`sentinel_notificacoes_reader` e NOLOGIN; nenhuma associacao a logins e criada.
O collector recebe SELECT/INSERT, sem UPDATE/DELETE. O futuro backend devera
aplicar identidade autenticada e isolamento por usuario; a tabela por si so
nao implementa autorizacao de usuario final.

## Carga e limites

`import_notification_state_catalog.py` simula por padrao, sem SQL. Valida todo
o envelope e recusa campos extras, usuarios vazios ou com espacos externos,
listas nulas/invalidas, duplicadas ou acima de 2.000 itens, datas invalidas e
chaves JSON repetidas. Nenhum valor e truncado, normalizado ou deduplicado.

Antes de gravar em producao: revisar a simulacao, verificar a instancia,
permissoes e backup PostgreSQL restauravel; criar uma copia congelada em
diretorio com ACL restrita. O JSON contem identidades: nao colocar a copia no
repositorio, em saida publica ou em anexos de chat. Nao publicar seu conteudo.
O diretorio privado deve ficar fora da arvore servida pelo aplicativo.

A migracao exige a instancia sentinel/5433 e data_directory especifico do
Rigel. Nao e idempotente: objetos existentes exigem revisao, nao reaplicacao.
DDL ainda nao executado nem homologado em PostgreSQL real nesta entrega.

`--check-database` exige `--source` explicito e consulta apenas contagens em
transacao READ ONLY. `--apply` exige a mesma copia revisada e seu digest exato.
A carga usa transacao, advisory lock e bloqueios de tabelas; recusa qualquer
destino preenchido e confere todos os campos antes de concluir. Nao executa
commit parcial, upsert, limpeza ou reaplicacao da carga inicial.

Os bloqueios de tabela usam ROW EXCLUSIVE, compativel com INSERT. O advisory
lock serializa as tentativas desse importador; a chave unica da fonte impede
repeticao concorrente da carga. Nao elevar grants para obter bloqueios mais
fortes. Esses bloqueios nao excluem escritores que ignorem o protocolo; nao
executar outros importadores ou escritas manuais nas tabelas durante a carga.

Esta entrega nao instala sincronizacao, muda o sino, coleta, marca eventos,
dispensa notificacoes ou cria historico retroativo. O JSON segue como fonte
operacional. Alteracoes posteriores a copia nao estarao no espelho inicial;
sincronizacao e troca de leitura/escrita exigem etapas proprias.

## Sincronizacao opt-in preparada

A carga 033 foi confirmada no Rigel: 1 fonte, 9 usuarios, 6.361 marcas,
digest inicial `e92370c4c1397f97d56766d7be8b058a43de10faa3cd7c20f4d4b04e709e62fb`.
O bloqueio inicial incompativel com SELECT/INSERT foi corrigido antes da carga;
nenhum grant adicional foi usado para executar o bootstrap.

034 prepara o sincronismo de sentido unico JSON -> SQL. Preserva os hashes
iniciais em colunas separadas, nao atualizaveis pelo collector. Usuarios e
marcas ganham `presente_na_fonte`; ausencias ficam retidas, nao apagadas e nao
sao usadas como estado atual. Isso nao e trilha completa de eventos/acoes.
Nao ha politica nova de expurgo; crescimento das linhas retidas exige acompanhamento.

A posicao de uma marca e mutavel: o limite de 2.000 pode deslocar a lista.
034 remove apenas a PK por posicao das marcas, preservando a UNIQUE existente
de fonte/usuario/tipo/ID como identidade. Uma UNIQUE parcial protege as posicoes
da lista atual. O escritor desativa a presenca antes de reordenar, dentro da
mesma transacao. A PK e o isolamento exato por usuario permanecem no cadastro.

`services/operational_notification_state.py` segue os workers paralelos locais:
poll a cada 30 segundos, somente no Rigel/producao e com enabled booleano true
em `instance/operational-postgres-notification-state-shadow.json`. O exemplo
permanece desabilitado. `initial_digest` deve ser o digest inicial confirmado.
Nenhum novo segredo, login ou acesso SQL de usuario final e instalado.

O writer usa lock entre processos, advisory lock e ROW EXCLUSIVE. Verifica
linhagem inicial, hash de todo o conteudo SQL atual e marcador antes de escrever;
SQL divergente bloqueia o ciclo, nao e reparado silenciosamente. Recibos mais
antigos nao sobrescrevem capturas novas e conflitos no mesmo instante bloqueiam.
Os campos atuais e todos os registros presentes sao conferidos antes do commit.
O JSON e relido antes e depois da atualizacao; alteracao detectada aborta a
transacao, preservando a escrita nativa. JSON e SQL nao compartilham transacao:
mudancas posteriores a ultima conferencia serao vistas no proximo ciclo.

`sync_notification_state_catalog.py --current --initial-digest DIGEST` faz
conferencia SQL somente leitura, sem criar recibo/lock. Apos configurar o
digest inicial, `--current` dispensa esse argumento. A conferencia exige 034;
nao executar antes da migracao. `--capture --initial-digest DIGEST` grava apenas
um recibo com hashes e horario de leitura, nunca usuarios, IDs ou mensagens.
`--apply --expected-digest DIGEST_DO_RECIBO` exige recibo atual conferido. A
aplicacao manual continua explicita; nao e necessaria em cada ciclo do worker.

O recibo publicado antes da tentativa nao prova commit; usar o marcador e a
conferencia do conteudo SQL para confirmar. Datas viewed_at/cleared_at seguem
textuais, sem fuso inferido; lido_em e sincronizado_em nao sao datas de acoes.
Nenhuma funcao de notification_center.py nem rota vista/limpeza foi modificada.
Marcas de usuarios distintos nao se misturam e alertas persistentes continuam
independentes das marcas. A aplicacao segue lendo e escrevendo no JSON.

Antes de ativar: testes, novo backup restrito do estado pos-033, aplicacao
controlada de somente 034, conferencia da carga inicial, configuracao opt-in
e um reinicio do web. Confirmar marcador/conteudo em dois ciclos. Restauracao
de dados/estrutura foi testada no banco isolado informado pelo operador;
permissoes/globais e sincronizacao real pos-034 ainda exigem conferencia.
Se houver problema, desabilitar enabled e preservar arquivos/tabelas; nao
refazer 033 ou repetir o bootstrap. Nenhuma reversao automatica foi adicionada.

## Leitura opcional por usuario preparada

034 foi aplicada no Rigel e a sincronizacao automatica foi confirmada em dois
ciclos em 10/12/2026: 16:03:50 e 16:04:24 -03:00, com conteudo integral conferido.
Isso nao comprova novas acoes de usuarios nesses horarios.

`services/notification_state_reader.py` prepara uma leitura opcional, desabilitada
por padrao em `instance/operational-postgres-notification-state-read.json`.
Usa apenas os registros SQL presentes, confere todos os campos e os hashes de
conteudo/linhagem/marcador em transacao READ ONLY. O marcador exige fuso e idade
maxima de 120 segundos; a memoria local expira em 10 segundos, com poll de 5.
Nenhuma nova migracao, grant ou credencial e necessaria para esse leitor tecnico.

A unica integracao esta em `decorate_with_read_state`, depois da leitura JSON
e da selecao da identidade exata. A rota continua fornecendo `current_user.get_id()`;
nenhuma identidade enviada pelo cliente substitui esse argumento. O helper SQL
devolve somente o estado desse usuario, sem normalizar caixa ou espacos, nem
fundir usuarios com IDs de notificacao iguais. Chamadas com `path` explicito
continuam exclusivamente locais, preservando o contrato de fontes alternativas.

A projecao exige igualdade integral entre o estado local desse usuario e o
estado SQL confirmado, incluindo ordem, presenca de campos e datas textuais.
Uma marca ou data recem-gravada no JSON tem precedencia: enquanto o poll SQL nao
acompanhar, usa fallback desse usuario. Alteracao em outro usuario nao obriga
fallback global. Usuarios desconhecidos nao sao acrescentados a partir do SQL;
registros retidos fora da fonte atual nao sao projetados.

O worker nao consulta equipamentos, gera notificacoes ou escreve no JSON. As
regras de alerta persistente, montagem/filtro de eventos e rotas POST seen/clear
permanecem nativas. Essa entrega nao muda gravacao direta para PostgreSQL nem
remove a dependencia do JSON; ela e uma leitura validada com fallback local.

`audit_notification_state_reader.py` consulta apenas configuracao e telemetria
por padrao. SQL exige `--check-database`, que nao ativa memoria nem grava status.
A saida traz somente contagens e diagnosticos fixos, nunca usuarios, IDs ou
mensagens. O consolidado passa a incluir 17 leitores; este aparece desabilitado
ou sem telemetria ate a ativacao controlada. Nenhuma navegacao visual adicional
e exigida para a auditoria de prontidao.

## Escrita SQL exclusiva preparada

Decisao revisada: nao manter JSON ou SQLite como fallback persistente das marcas.
`services/notification_state_primary.py` prepara leitura e escrita diretas,
desabilitadas por padrao. Nao ha fila local, replay ou cache de identidades em
arquivo. Esta decisao e somente para o estado do sino; nao migra outras fontes
JSON do Sentinel. JSONB dentro do PostgreSQL armazena os campos revisados, nao
arquivos locais, credenciais ou mensagens dos alertas.

035 cria `estado_sino_usuarios`, com chave textual exata e estado JSONB, e um
marcador imutavel de carga em `estado_sino_migracao`. As tabelas antigas ficam
separadas: nenhum writer do espelho pode sobrescrever o estado SQL primario.
Nao sao concedidos DELETE ou UPDATE do marcador ao collector. PUBLIC, API e
leitores genericos nao recebem acesso. A atual credencial tecnica continua usada;
nao e criado acesso SQL direto para usuarios do sino.

Cada escrita cria/bloqueia apenas a linha do usuario autenticado, mescla a lista
e confirma a transacao antes de retornar sucesso. Conserva ordem, limite de 2000,
ausencia de campos, identidades exatas e regras de alertas persistentes. Datas
novas usam UTC explicito; datas legadas sao preservadas sem conversao. Repetir IDs
nao duplica marcas, mas uma nova tentativa e uma nova observacao de horario.
Nao ha garantia de exactly-once nem fila de reenvio. Perda da resposta durante
commit pode deixar resultado incerto; a leitura posterior confirma o estado.

No modo SQL, erro de conexao/commit/conteudo nao consulta nem escreve JSON e as
rotas retornam 503 sem sucesso. A interface so marca leitura apos resposta OK;
na falha de atualizacao pode manter alertas ja carregados em memoria da pagina.
Uma pagina nova pode ficar sem o sino ate a recuperacao do banco. Nao existe
garantia de disponibilidade durante queda do PostgreSQL. Escrita recupera na
proxima tentativa; nada e reenviado automaticamente.

Procedimento de ativacao (ainda nao executado; nao basta fazer pull):

1. Testar e criar backup restrito atualizado; aplicar somente 035 com admin.
2. Garantir espelho atualizado, parar web, monitor e demais escritores nativos.
3. Executar `migrate_notification_state_primary.py` sem argumentos para obter
   digest atual; nao usa banco nem altera arquivos. Em seguida executar com
   `--apply --web-stopped --expected-digest DIGEST`. Exige espelho integralmente
   igual ao JSON e bloqueia destino previamente preenchido. `--web-stopped` e
   confirmacao do operador, nao deteccao automatica de processos. Conferir com
   `--check-database`; nao repetir carga se a confirmacao for incerta.
4. Sob ACL restrita, configurar `instance/notification-state-storage.json` como
   `{"backend":"postgresql"}` e criar `instance/notification-state-sql-only.json`
   com `{"version":1}`. O segundo arquivo nao contem identidades: e uma trava
   que impede retornar ao JSON se a configuracao sumir ou mudar para legacy.
   Configuracao invalida tambem bloqueia operacoes, nunca habilita fallback.
5. Desabilitar as configuracoes shadow/read antigas do estado de notificacoes.
   O novo poll tambem ignora o espelho no modo SQL. Manter a trava na instancia
   e em todos os reinicios; nao a apagar como tentativa de rollback.
6. Com web ainda parado, retirar o JSON operacional de sua pasta de execucao
   e inventariar copias congeladas/backups conforme politica de retencao. Nao ha
   exclusao automatica de arquivos nesta entrega; guardar backups com acesso
   restrito nao equivale a manter fallback em runtime. Iniciar web e conferir
   API, gravacao/isolamento e falha de banco de forma controlada.

`--check-database` usa somente SQL, valida todos os estados e exporta contagens.
O antigo leitor validado e sua auditoria medem o espelho, nao o novo backend;
apos a troca, usar esta conferencia especifica. O consolidado antigo podera
mostrar esse leitor como desabilitado; nao reativa-lo para tornar o painel verde.
Rollback nao pode simplesmente ligar JSON antigo: isso perderia acoes SQL novas.
Exige parada, exportacao revisada do SQL e reconciliacao explicita. Testes locais
usam modelos transacionais; privilegios e concorrencia real SQL exigem ensaio
controlado antes da ativacao em producao.

## Troca confirmada e acompanhamento agregado

Em 11/12/2026, a carga primaria foi confirmada no Rigel: 9 usuarios, 5163 marcas
vistas e 1198 dispensadas. O probe real de escrita foi revertido por rollback;
nenhuma marca de teste foi mantida. O web voltou com porta 5000 no PID 6768 e
healthcheck confirmado, depois da janela inicial sem listener. Isso nao comprova
uma nova acao de usuario apos a troca nem conclui a migracao dos demais dominios.

A auditoria agora reconhece automaticamente a persistencia exclusiva do sino,
sem exigir reativar o leitor/espelho aposentados. O worker existente valida SQL
somente leitura e publica apenas telemetria agregada; nenhum dado de usuario
volta a ser persistido em arquivo. Os contadores de backend sao em memoria,
por processo, e so incrementam sucesso de escrita apos confirmacao de commit.
Nao sao historico de acoes ou trilha de auditoria. Reiniciar o web zera esses
contadores, nao o estado SQL. Ver detalhes no documento de leitores consolidados.
