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
