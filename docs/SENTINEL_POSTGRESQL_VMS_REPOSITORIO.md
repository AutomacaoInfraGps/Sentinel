# Repositorio SQL de VMs preparado

Atualizacao de 11/12/2026: 036/037/038 foram aplicadas no Rigel com destino vazio.
A chave recuperavel foi instalada e conferida; o operador confirmou os materiais
de recuperacao guardados. Ver [recuperacao de VMs](SENTINEL_POSTGRESQL_VMS_RECUPERACAO.md).
Nao repetir essas migracoes nem substituir a chave existente.

## Cadastro inicialmente vazio

O usuario informou a exclusao da unica VM. O objetivo permanece padronizar o
modulo com PostgreSQL para que as proximas inclusoes usem o repositorio SQL,
sem restaurar a VM excluida ou exigir uma VM ficticia para inicializar o modulo.
A ultima conferencia SQL enviada mostrou as quatro tabelas runtime vazias;
a exclusao da fonte precisa ser confirmada por nova simulacao no Rigel.

`migrate_vm_runtime.py --initialize-empty` permite simular somente uma origem
JSON explicitamente igual a uma lista vazia. Arquivo ausente, ilegivel, invalido,
objeto, null ou lista com registros continuam bloqueados; nao significam cadastro
vazio. Sem essa opcao o importador continua recusando listas vazias.

Para inicializar, ainda sao exigidos `--apply`, digest da simulacao atual,
escritores parados, conta runtime confirmada e ausencia de listener web. Uma unica
transacao confere as quatro tabelas vazias e grava somente o marcador de ativacao.
Nao cria cadastro, declaracao, acesso ou vinculo regional e nao acessa a chave
de credenciais. Falha de commit nao autoriza repeticao automatica. Destino ja
preenchido ou inicializado e recusado, inclusive se nao houver VMs cadastradas.

A inicializacao nao muda flags nem retira o JSON: ativar o backend exige etapa
explicita posterior. Inclusoes futuras devem usar a autorizacao e os vinculos
do repositorio existente; credenciais futuras usam a chave ja preparada.
Nao executar novamente o antigo bloco com digest de uma VM. Nenhuma carga
vazia ou ativacao SQL produtiva foi comprovada pelos testes locais.

No modo primario, o worker existente publica uma conferencia SQL somente leitura
do marcador e das contagens, sem consultar o JSON antigo nem decifrar credenciais.
`audit_vm_catalog_reader.py --check-database` confere diretamente esse repositorio;
sem a opcao, le apenas a telemetria. A auditoria consolidada tambem permanece sem
SQL e reconhece o backend exclusivo, inclusive com zero VMs. Falha SQL ou
telemetria vencida nao e apresentada como prontidao. As contagens nao comprovam
CRUD no navegador, conectividade ou monitoramento de hipervisores.

### Diagnostico sem nova parada

Em 11/12 o operador confirmou cadastro legado vazio, as quatro tabelas runtime
vazias, permissao de INSERT no marcador e EXECUTE no advisory lock. A tentativa
anterior nao foi confirmada; o web foi religado com HTTP 200. Esses fatos nao
identificam a causa da falha e nao justificam alterar chaves ou ampliar grants.

`migrate_vm_runtime.py --diagnose-empty` testa o caminho SQL da inicializacao
vazia em transacao obrigatoriamente revertida. NAO e somente leitura: tenta
inserir o marcador privado, mas nao chama commit nem seleciona backend. Exige
Rigel/producao, backend ainda legado, fonte valida sem registros e destino
inteiramente vazio; recusa autocommit. Nao cria VMs, acessa credenciais ou altera
flags. Mantem os mesmos locks, limites de tempo e conferencias de origem.
Este modo nao exige parar o web porque nenhuma alteracao SQL pode ser confirmada
e o runtime ainda nao usa essas tabelas. Nao substitui os requisitos da ativacao.

A conexao e aberta fora de um contexto que confirme commit; rollback e close
executam tanto no sucesso quanto na falha. Falha de rollback ou close impede
relatorio de sucesso. Destino previamente preenchido e recusado sem limpeza.
Os testes locais usam modelo transacional, nao provam execucao no PostgreSQL real.

Erros agora mostram somente etapa fixa, codigo da aplicacao e SQLSTATE validado,
inclusive quando o erro SQL original foi encapsulado. Mensagens livres, comandos,
parametros e valores do driver continuam omitidos. Falha antes da inicializacao
SQL nao e mais rotulada como possivel commit. Falha de carga real continua
exigindo conferencia antes de repetir, independentemente do ensaio com rollback.

## Escopo desta entrega

`services/vm_repository.py` implementa o contrato comum para listagem, consulta,
cadastro, alteracao cadastral, declaracoes, credenciais e exclusao por ID.
Os consumidores web, CLI, vm_manager e executar_tudo agora possuem adaptadores
opt-in em services/vm_storage.py. Permanecem DESATIVADOS por padrao. Nao cria
configuracao, worker, arquivo de VM, recibo com dados ou fallback. Nao altera o sino.

036, 037 e 038 ja foram aplicadas e conferidas vazias no Rigel. Nao executar DDL
ou retirar data/vms.json apenas por atualizar o codigo. A inicializacao vazia
e a ativacao do backend continuam sendo etapas explicitas.

O modulo so conecta quando uma operacao explicita e chamada. A conexao padrao
exige Rigel/producao e usa a credencial tecnica existente; testes injetam modelo
SQL e protetor em memoria. Nao sao consultados equipamentos, DNS ou hipervisores.

## Separacao e privilegios

- vm_runtime_cadastro: ID exato, IP unico sem prefixo de rede, FK regional,
  campos cadastrais revisados em JSONB, revisao positiva e horarios de gravacao.
- vm_runtime_declaracoes: estado/campos tecnicos declarados, origem controlada e
  IP a que se referem. Horario de gravacao nao substitui coleta ausente.
- vm_runtime_acesso: somente mecanismo e blob DPAPI autenticado, associado a VM.
  Nenhuma coluna de senha/conta em claro, nenhum arquivo novo para esses segredos.

As tres tabelas sao privadas, sem grants a PUBLIC, sentinel_reader ou sentinel_api.
Collector recebe apenas os comandos/colunas usados pelo repositorio. DELETE do
cadastro remove declaracoes e credenciais associadas via FK CASCADE. Nao ha nova
trilha de historico/acoes ou politica de retencao. 018 e seus dados ficam intactos.
Os hashes de origem e o espelho antigo nao sao reescritos como se fossem novos.

Permissoes SQL da conta tecnica NAO substituem escopo AD/autorizacao da aplicacao.
Futuros adaptadores devem preservar esses filtros antes de expor ou alterar VMs.
Este modulo nao oferece endpoint publico nem acesso SQL para usuarios finais.

## Transacoes e concorrencia

Cada alteracao usa conexao transacional. So retorna sucesso depois do contexto
de conexao confirmar commit. Falha de conexao/commit nao volta a JSON, nao retorna
lista vazia e nao gera mensagem contendo valores do driver ou dados operacionais.
Resultado incerto de commit exige leitura posterior; nao ha replay automatico.

Cadastro novo gera UUID; IDs existentes podem ser preservados pelo futuro
importador. A API futura nao deve permitir que o cliente escolha um ID novo.
Duplicidades de ID/IP sao resolvidas pelas restricoes SQL, nao so por preconsulta.
Regional exige codigo exato e pai presente na validacao; somente o rotulo RJ
ja revisado tem correspondencia especial. Nao ha normalizacao RG_* ou fusao com
servidores. FK protege existencia do pai; presenca e conferida antes da escrita,
nao ha garantia de impedir uma desativacao regional concorrente depois da leitura.

Alterar cadastro, trocar credencial ou excluir exige revisao esperada. Um escritor
desatualizado recebe conflito em vez de sobrescrever outro. Mutacoes bloqueiam a
linha do cadastro primeiro; declaracoes sao lidas em uma NOVA consulta apos o lock,
para incorporar atualizacoes do filho que tenham terminado enquanto se aguardava.
Nao salvar lista completa lida antes por outro processo.

Declaracoes exigem IP esperado. Se o IP cadastral mudou, rejeita resultado tardio.
Declaracoes anteriores continuam inspecionaveis mas nao sao mescladas no registro
nativo do novo alvo. A primeira declaracao para o novo IP nao herda hardware do
IP antigo. Origem e do ultimo conjunto declarado, nao prova origem de cada campo.
Origens disponiveis so afirmam declaracao legada/operacional; nao comprovam coleta
real, disponibilidade do hipervisor ou hardware medido. Datas legadas sem fuso,
ausencias e valores nulos sao preservados sem inventar um horario de coleta.

## Credenciais no banco, protecao Windows

O repositorio usa Fernet da biblioteca cryptography para proteger conta/senha.
DpapiCurrentUserProtector protege apenas a copia local da chave independente
guardada no cofre. O envelope cifrado inclui versao e ID da VM.
Trocar blobs entre VMs e rejeitado ao decifrar. Listar/consultar cadastro nao le o
blob nem inicializa DPAPI. Descriptografia e uma chamada explicita separada para
o futuro adaptador autorizado de conexao. Objetos de registro/acesso omitem dados
no repr; isso nao torna seguro imprimir seus atributos ou serializar credenciais.

Whitespace de senha e significativo. Nao ha cache persistente de VMs ou copia de
credenciais em JSON/SQLite. A credencial tecnica de acesso ao PostgreSQL continua
no cofre criptografado ja existente, sem alteracao por este modulo.

DPAPI CurrentUser depende da conta Windows e suas chaves/perfil. pg_dump SOZINHO
nao recupera o acesso. A nova recuperacao usa a chave independente e o bundle
protegido guardados no cofre: permite instalar a mesma chave em outro perfil,
sem precisar decifrar o DPAPI antigo. Antes de ativar, ensaiar uso sob as contas
reais, conferencia da chave retirada do cofre e restauracao SQL/acesso.
Sem isso, NAO apagar o cadastro antigo nem anunciar recuperacao plena.
Usuario privilegiado executando como a conta da aplicacao pode descriptografar;
proteger a conta, permissao do processo e backups continua necessario.

Metadados/declaracoes rejeitam chaves conhecidas de acesso mesmo aninhadas, campos
desconhecidos e payloads fora dos limites. Isso nao e DLP de texto livre: senha
digitada em descricao/log/mensagem exige revisao. Nenhum dado real foi importado.

## Verificacao e proximos passos

Testes exercitam CRUD, rollback, revisao, duplicidade, leitura sem descriptografia,
vinculo regional, recusa de segredo em metadata, IP trocado e associacao do blob.
Usam modelo transacional e tokens opacos em memoria, NAO uma implementacao fake
apresentada como criptografia real. PostgreSQL/privilegios e DPAPI reais ainda
precisam de ensaio controlado. Nao foi simulado como comprovado um teste SQL real
de concorrencia entre processos.

A carga atomica e sua auditoria foram preparadas em migrate_vm_runtime.py.
Faltam os ensaios reais de runtime/conta e a execucao aprovada do roteiro de
corte/recuperacao. O JSON de VMs ainda e a fonte ativa no Rigel. Nenhuma migracao
deve ser aplicada por causa desta entrega.

## Adaptadores preparados, nao ativados

Sem instance/vm-storage.json e sem trava, o comportamento cadastral legado e
preservado. Um futuro corte usara backend postgresql e a trava permanente
instance/vm-sql-only.json com version 1. Configuracao invalida, falta de
configuracao com trava presente ou tentativa de voltar a legacy com trava
produzem erro, nunca leitura/recriacao de data/vms.json. Nao criar esses arquivos
agora. A conta Windows e o contexto Rigel/producao continuam obrigatorios.

037 propoe vm_runtime_ativacao, inicialmente VAZIA. Cada transacao de runtime
SQL exige seu marcador. Criar tabelas vazias e mudar uma flag NAO habilita uma
lista vazia como cadastro valido. A proposta 037 agora concede SELECT e INSERT
no marcador ao collector para a carga inicial atomica, sem UPDATE ou DELETE.
O importador grava o marcador por ultimo; nenhum adaptador de runtime o cria.

- Web: listagens/cadastro/exclusao/declaracoes usam repositorio. Erro SQL/config
  retorna success false e HTTP 503; conflito retorna 409, dados invalidos 400 e
  registro ausente 404. Nao transforma indisponibilidade em lista vazia.
- Credenciais de conexao sao consultadas explicitamente no SQL, sem recorrer ao
  environment.json ou ao antigo JSON de VMs. Alvo e blob sao lidos numa unica
  transacao de snapshot. Isso nao impede alteracao do alvo depois dessa leitura;
  resultado tardio e recusado ao gravar se o IP cadastral tiver mudado.
- O verificador SQL usa o caminho vm_manager declarado, nao a simulacao de
  hardware da antiga funcao web. Nao se afirma estado real do hipervisor.
- CLI nao salva a lista inteira em SQL. Alteracoes/exclusoes exigem a revisao
  da selecao carregada; nomes ambiguos sao recusados. Nao normaliza RG_* nem
  infere vinculos novos. A senha do prompt usa getpass, preservando espacos.
- executar_tudo seleciona SQL antes de consultar a existencia do arquivo legado.
  Falha gera o erro do modulo de VMs, sem usar dados locais. Metadados listados
  nao recebem credenciais; somente a chamada remota explicita as solicita.
- O leitor optativo antigo (018) e desabilitado no modo primario para nao abrir
  o arquivo retirado nem sobrepor o novo cadastro com o espelho anterior.

Os cinco auxiliares PowerShell de vm_manager agora recebem conta/senha como JSON
no stdin do processo filho, sem interpolar esses valores no script temporario
ou nos argumentos. Aspas, Unicode e espacos da senha nao sao reescritos. Os
scripts temporarios ainda existem como codigo sem credenciais; nao sao fallback
de dados. No modo SQL, RDP solicita credenciais interativamente e nao popula
cmdkey nem descriptografa a senha do banco para gerar o arquivo RDP.

Esses controles nao protegem contra um processo privilegiado inspecionando a
memoria nem garantem DLP de saida remota/texto livre. Nenhum equipamento foi
consultado nos testes. Transporte stdin/PowerShell real, DPAPI das contas reais,
privilegios PostgreSQL e recuperacao precisam de ensaio antes da ativacao.

Testes adicionais executam os adaptadores e funcoes web isoladas, com SQL
modelado, PowerShell simulado e acesso ao arquivo legado proibido. Exercitam
falha de commit sem replay, configuracao incompleta, HTTP de erro, revisao
obsoleta, troca de IP/exclusao durante verificacao e ausencia de senha em
scripts/argv. Nao equivalem a ensaio em producao.

## Importador e auditoria preparados

`scripts/database/migrate_vm_runtime.py` nao escreve configuracao, copia JSON,
gera recibos em disco, altera 018 ou executa coleta. Sem flags, simula a partir
do cadastro local, sem banco e sem DPAPI. Pode receber --source para uma copia
congelada e restrita. A carga permanece limitada ao vinculo RJ ja revisado;
campos desconhecidos, JSON com chaves duplicadas, IDs/IPs repetidos e credenciais
parciais sao recusados. Nao funde VMs com servidores nem descarta silenciosamente
campos tecnicos. Datas sem fuso, nulos, ausencias, IDs e senha sao preservados;
declaracoes recebem origem legado_json, nao comprovacao de medicao.

O digest mostrado confirma somente cadastro, declaracoes e presenca de acesso.
NAO inclui valores de conta/senha, nao e aprovacao de uma senha especifica e nao
publica um hash da fonte que pudesse servir para testar senhas offline. Um hash
integral privado em memoria verifica se qualquer byte da origem mudou, inclusive
somente a senha, durante a operacao. Esse hash nao aparece no relatorio.

--apply exige Rigel/producao, backend ainda legado, --writers-stopped,
--runtime-account-confirmed e --expected-digest igual a simulacao revisada.
No Windows, consulta listeners TCP (inclusive IPv6 e wildcard) da porta 5000 e
processos web/monitor do projeto, sem inferir parada por timeout de conexao.
Listener ou processo ativo bloqueia a carga. Falha/saida invalida da consulta
tambem bloqueia. O erro informa apenas o diagnostico, sem comandos ou identidades.
Em outros sistemas, exige recusa explicita da conexao; sondagem inconclusiva bloqueia.
Essas confirmacoes NAO substituem parar o monitor/tarefa, CLI e coletor; ausencia
de listener nao comprova ausencia de todos os escritores. Nao existe trava SQL
capaz de impedir um processo legado de escrever JSON. Todos devem permanecer
parados ate finalizar configuracao, retirada da fonte ativa e inicio em SQL.

Antes de conectar, protege e testa o roundtrip de todas as credenciais com DPAPI.
Uma unica transacao adquire advisory lock do importador e exige as quatro tabelas
runtime vazias. Insere cadastro, declaracoes e blobs, confere o retorno e decifra
os blobs para comparar em memoria. Reconfere a origem antes de gravar o marcador
e antes de sair da transacao. Concorrencia entre importadores e serializada pelo
advisory lock; isso nao protege contra SQL manual que ignore esse protocolo.

Sucesso so sai depois do commit. Destino parcial/preenchido ou marcador existente
bloqueiam nova carga: nao ha UPSERT, limpeza, reimportacao nem replay automatico.
Falha/queda durante commit exige conferencia antes de qualquer nova gravacao.
A carga so habilita a prontidao SQL; NAO altera o backend ativo da aplicacao.

--check-database faz auditoria SQL somente leitura, inclusive depois da retirada
do JSON, sem inicializar DPAPI por padrao. --check-database --check-credentials
tambem decifra cada acesso existente, reportando apenas contagens. Executar essa
conferencia sob as contas Windows REAIS do web e dos demais executores antes de
ativar. A flag --runtime-account-confirmed e uma declaracao do operador, nao uma
verificacao automatica da identidade da tarefa agendada ou garantia de recuperacao
das chaves. Um teste em outra conta pode ler metadados e falhar no acesso, como
esperado com DPAPI CurrentUser. A auditoria nao afirma equivalencia com o arquivo
legado mais recente: confere estado SQL e marcador, sem abrir o arquivo.

## Sequencia de corte ainda nao executada

1. Conferir conta/perfil dos executores, transporte PowerShell real com dados
   sinteticos e recuperacao DPAPI; criar backup restrito e ensaiar restauracao.
2. Aplicar 036 e a versao atual de 037, conferindo tabelas runtime vazias e grants.
   Ambas ja foram aplicadas e estao vazias; nao repetir DDL. Preparar a chave e
   aplicar 038 sob controle antes da carga; ver roteiro de recuperacao.
3. Parar tarefa, monitor e TODOS os escritores de VMs. Congelar a fonte final
   com ACL restrita e revisar a simulacao/digest. Nao exportar seu conteudo.
4. Fazer a carga uma vez sob a conta Windows adequada; conferir SQL e acesso
   sob as contas reais. Falha exige manter escritores parados e investigar.
5. Selecionar backend SQL com trava permanente, desabilitar o leitor antigo e
   retirar data/vms.json da area operacional para arquivo de backup restrito.
   Confirmar que flags e usuarios tecnicos nao admitem retorno silencioso a JSON.
6. Iniciar web/coletor, aguardar healthcheck e conferir operacoes SQL. Testar
   indisponibilidade em ambiente controlado, sem derrubar o PostgreSQL produtivo.

Depois de escritas SQL, restaurar o JSON antigo nao e rollback valido: perderia
alteracoes. Recuperacao usa backup/estado SQL atual e chaves DPAPI da conta;
arquivos legados restritos sao backup de migracao, nunca fallback operacional.
Nao retirar os meios de recuperacao antes do ensaio. Nenhuma dessas etapas foi
executada pelos testes locais, que usam SQL modelado e protetor em memoria.
