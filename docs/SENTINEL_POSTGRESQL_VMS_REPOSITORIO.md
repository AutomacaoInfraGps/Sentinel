# Repositorio SQL de VMs preparado

## Escopo desta entrega

`services/vm_repository.py` implementa o contrato comum para listagem, consulta,
cadastro, alteracao cadastral, declaracoes, credenciais e exclusao por ID.
Os consumidores web, CLI, vm_manager e executar_tudo agora possuem adaptadores
opt-in em services/vm_storage.py. Permanecem DESATIVADOS por padrao. Nao cria
configuracao, worker, arquivo de VM, recibo com dados ou fallback. Nao altera o sino.

036 e 037 sao propostas de esquema: NAO foram aplicadas no Rigel. Nao executar DDL
ou retirar data/vms.json nesta etapa. Agrupar a integracao dos consumidores e o
importador antes da proxima parada evita novos ciclos parciais de deploy.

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

O repositorio reutiliza `DpapiCurrentUserProtector`, sem implementar criptografia
propria. Conta e senha sao protegidas juntas; o envelope inclui versao e ID da VM.
Trocar blobs entre VMs e rejeitado ao decifrar. Listar/consultar cadastro nao le o
blob nem inicializa DPAPI. Descriptografia e uma chamada explicita separada para
o futuro adaptador autorizado de conexao. Objetos de registro/acesso omitem dados
no repr; isso nao torna seguro imprimir seus atributos ou serializar credenciais.

Whitespace de senha e significativo. Nao ha cache de segredos ou persistencia de
credenciais em JSON/SQLite. A credencial tecnica de acesso ao PostgreSQL continua
no cofre criptografado ja existente, sem alteracao por este modulo.

DPAPI CurrentUser depende da conta Windows e suas chaves/perfil. pg_dump SOZINHO
nao garante recuperar esses segredos em outra maquina/conta. Antes da ativacao:
ensaiar protect/unprotect sob a conta REAL do web e dos demais executores,
restauracao do banco e recuperacao das chaves DPAPI; definir troca de conta e
reprotecao. Sem isso, NAO apagar o cadastro antigo nem anunciar recuperacao plena.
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

Faltam preparar a carga atomica revisada com credenciais protegidas, auditoria
de runtime/conta e roteiro de corte/recuperacao. O JSON de VMs ainda e a fonte
ativa no Rigel. Nenhuma migracao deve ser aplicada por causa desta entrega.

## Adaptadores preparados, nao ativados

Sem instance/vm-storage.json e sem trava, o comportamento cadastral legado e
preservado. Um futuro corte usara backend postgresql e a trava permanente
instance/vm-sql-only.json com version 1. Configuracao invalida, falta de
configuracao com trava presente ou tentativa de voltar a legacy com trava
produzem erro, nunca leitura/recriacao de data/vms.json. Nao criar esses arquivos
agora. A conta Windows e o contexto Rigel/producao continuam obrigatorios.

037 propoe vm_runtime_ativacao, inicialmente VAZIA. Cada transacao de runtime
SQL exige seu marcador. Criar tabelas vazias e mudar uma flag NAO habilita uma
lista vazia como cadastro valido. Collector recebe apenas SELECT no marcador;
o futuro roteiro de carga/ativacao precisara de autorizacao especifica para
grava-lo apos validar a carga. Nenhum adaptador cria esse marcador.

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
