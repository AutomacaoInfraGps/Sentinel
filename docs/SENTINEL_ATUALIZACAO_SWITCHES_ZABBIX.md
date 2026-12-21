# Atualizacao unica de switches pelo Zabbix

## Comportamento

A tela oferece uma unica acao **Atualizar switches**. O job busca hosts,
interfaces/IPs, host groups/regionais, manutencoes e problemas ativos usando
o coletor em lote existente. Aplica as regras atuais de problemas, uplinks,
manutencao direta e metadados manuais. Publica o inventario e seus estados
uma vez pelo backend selecionado; em SQL, o snapshot e a projecao normalizada
participam da mesma transacao existente. A revisao e capturada antes da coleta
e a conferencia concorrente continua obrigatoria. Nao repete migracao ou muda flags.

O botao anterior Verificar todos percorria os switches e executava uma
publicacao parcial para cada host. Essa passagem foi retirada do job completo.
Consultas individuais e por regional mantem seus fluxos existentes. O novo
job usa uma instancia privada de `ZabbixSwitchRefresh`, sem alterar a instancia
compartilhada antes da publicacao. `GerenciadorSwitches` continua como base;
o arquivo do gerenciador nao precisa ser alterado nesta entrega.

POST `/api/switches/verificar` executa o processo completo, inclusive para
clientes sincronos. POST `/api/switches/recarregar` permanece compativel e usa
o mesmo processo. A interface remove o segundo botao e seu JavaScript duplicado.
Apos sucesso, recarrega a pagina para reconstruir grupos/cards com o inventario
SQL atual; apenas atualizar estados no DOM antigo deixaria hosts novos de fora.
Falha ao iniciar o job tambem encerra o overlay de carregamento.

## Falhas e limites

O coletor privado exige envelope API valido, sem error, com lista result em
cada chamada. Guarda a falha ate a fronteira de publicacao, mesmo quando um
helper antigo de alertas captura a excecao. Assim, falha de API nao pode virar
inventario parcialmente removido ou ausencia de alertas supostamente confirmada.
Inventario vazio, erro SQL, falha de commit e conflito nao concluem o job com sucesso
e nao geram um cache JSON de fallback no modo primario.

O erro relatado pelo operador foi `Observacao SQL de switches nao confirmada
(indisponivel)`. Essa mensagem generica nao identifica uma causa SQL especifica.
O novo fluxo retira a sequencia de gravacoes individuais do botao e foi testado
com o escritor real de projecao via modelo transacional. A confirmacao na
producao ainda e necessaria. Se falhar novamente, o logger do repositorio agora
publica apenas `switch_sql_failure write=<bool> type=<classe> sqlstate=<codigo>`,
sem texto da excecao, consultas, hosts, IPs, valores ou credenciais. A categoria
da API continua sanitizada. SQLSTATE so e emitido se tiver formato valido.

Atualizar switches usa os fatos disponiveis no Zabbix e as regras existentes;
nao executa teste de rede direto nem comprova saude fisica por si so.
**Verificar firmwares** continua separado: consulta a versao na WebUI publica
de cada switch e persiste no inventario de firmware. Nao executa upgrade.
Um retorno 136/173 significa consultas concluidas para 136 alvos; nao comprova
consulta bem-sucedida dos 37 restantes nem atualizacao de software executada.

## Validacao e publicacao

Testes executam o coletor em lote com 173 respostas sinteticas, snapshot e
projecao SQL reais via modelo de transacao, um unico UPDATE da autoridade por
job, os dois modos compativeis, falhas de API opcional capturadas por helpers,
falhas SQL sem falso sucesso, contextos Flask e regressao do inventario firmware.
O JavaScript real do botao foi executado com AJAX/jobs simulados: um POST,
atualizacao dos resultados e recarga apos sucesso; falha encerra o overlay
sem recarga. Isso nao e uma sessao de navegador produtiva.

Publicar o codigo e reiniciar somente a web pelo `servico_web.ps1`, na conta
operacional atual. Nenhuma carga ou reativacao SQL e necessaria. Conferir a
acao Atualizar switches, novos totais e ausencia do botao duplicado; se houver
falha, coletar apenas o retorno sanitizado e a linha `switch_sql_failure`.

## Sino com cache operacional anterior ao inventario SQL

O operador confirmou a interface da atualizacao unificada e depois reportou
o sino em reconexao. GET `/api/notifications` respondeu HTTP 409, code conflito,
com a mensagem de estado SQL de switches nao confirmado. A tela do sino usa
essa mensagem generica de reconexao tanto para falha HTTP quanto timeout;
o retorno da API identificou o dominio que estava bloqueando a resposta.

O sino ainda selecionava switches do snapshot operacional e os validava contra
o inventario primario. IDs removidos ou vinculos regionais antigos podiam
conflitar, como ja ocorrera no mapa. No modo SQL, a composicao agora seleciona
o inventario atual e seus vinculos SQL antes do filtro de permissoes. Nao
adiciona registros depois do filtro e nao usa aliases do cache para vincular
switches. Hosts sem vinculo continuam sujeitos a mesma politica de acesso.

Nao reaplica o leitor de espelho por regional sobre uma lista ja obtida da
autoridade. A leitura nativa e unica por requisicao; estado, manutencao e
associacao atuais substituem o cache. Somente changed_at de uma observacao
com mesma identidade, regional, status e ultima_verificacao pode ser preservado.
Isso nao altera os criterios de frescor dos grupos nem cria coleta nova.

O backend de marcas de leitura/dispensa e sua validacao continuam inalterados.
Nao limpa o sino, escreve marcas sinteticas, modifica JSON, altera flags ou
executa cargas. Falha real de SQL continua propagando erro tipado, em vez de
retornar ausencia de alertas ou um inventario antigo como confirmado.

Testes cobrem GET HTTP real com dados sinteticos, cache antigo ou vazio,
permissoes, IDs removidos/movidos, manutencao, mudanca de status, metadados de
ocorrencia e erro SQL preservado. Publicar e reiniciar somente a web; conferir
o sino e GET `/api/notifications` na sessao autenticada.
