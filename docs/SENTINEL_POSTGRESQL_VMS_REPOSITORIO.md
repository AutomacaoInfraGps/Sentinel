# Repositorio SQL de VMs preparado

## Escopo desta entrega

`services/vm_repository.py` implementa o contrato comum para listagem, consulta,
cadastro, alteracao cadastral, declaracoes, credenciais e exclusao por ID. Ainda
nao e chamado pelo web, CLI, vm_manager ou executar_tudo. Nao cria configuracao,
worker, arquivo de VM, recibo com dados ou fallback. Nao altera o sino.

036 e somente proposta de esquema: NAO foi aplicada no Rigel. Nao executar DDL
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

Faltam integrar TODOS os consumidores mapeados, preparar carga revisada com
credenciais protegidas, auditoria de runtime/conta, trava de backend exclusivo e
erros HTTP/CLI coerentes. O JSON de VMs ainda e a fonte ativa. Nenhuma outra
migracao deve ser reaplicada por causa desta entrega.
