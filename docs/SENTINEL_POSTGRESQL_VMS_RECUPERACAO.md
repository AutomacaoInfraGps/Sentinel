# Recuperacao das credenciais de VMs

## Estado atual

Preparado em desenvolvimento, NAO ativado no Rigel. 036 e 037 ja foram aplicadas
com as quatro tabelas vazias; 038 ainda precisa ser aplicada, uma unica vez sob
controle, antes da carga. Nao repetir 036/037. O JSON continua sendo a fonte ativa.
Nenhuma chave real foi criada, nenhuma senha de VM foi importada nesta entrega.

O dump anterior as tabelas foi restaurado em
sentinel_restore_vm_20261211_085113_075 (51 regionais, 76 servidores, 49 firewalls).
Isso nao recupera DPAPI. O teste real de DPAPI e stdin PowerShell na conta atual
do web passou, mas so valida essa conta/perfil existente.

## Protecao e material de recuperacao

Credenciais passam a usar Fernet autenticado de cryptography (dependencia ja
fixada no repositorio), sem implementar cifra propria. Envelope cifrado continua
incluindo versao, ID exato da VM, conta e senha. Troca de blobs entre VMs, chave
errada e adulteracao sao recusadas. O timestamp do token Fernet nao e secreto.
Referencia: https://cryptography.io/en/stable/fernet/

A chave independente tem 32 bytes, apresentada como 64 caracteres hexadecimais.
Gerar ALEATORIAMENTE no cofre de senhas com alfabeto 0123456789abcdef e comprimento
64. Nao usar senha humana, sequencia repetida ou uma senha existente. O validador
verifica formato, nao pode comprovar entropia nem que o cofre foi guardado.

Guardar no cofre uma entrada exclusiva para a chave de VMs. NAO colocar a chave
em SQL, JSON em claro, variavel de ambiente, argumento, chat ou log. O utilitario
so recebe a chave em prompt protegido e recusa entrada redirecionada ou fallback
que pudesse exibi-la. No Windows mostra um asterisco por caractere, com Backspace
e colagem explicita por Ctrl+V. So consulta a area de transferencia quando Ctrl+V
e pressionado; o conteudo fica em memoria, nunca em argumentos/log. Valida o
formato antes de pedir confirmacao. Nao gera nem imprime a chave.

No Rigel, instance/vm-key/key.json contem SOMENTE a copia DPAPI-protegida da chave
e um token sintetico de conferencia Fernet. Nao contem registros/credenciais de
VMs nem chave em claro, e nao e fallback de dados. A pasta e criada nova, com ACL
para a conta atual, SYSTEM e Administradores. Pasta/arquivo existente e recusado;
nao corrigir erro apagando uma chave existente. Falha pode deixar artefato parcial
e exige conferencia, nao substituicao automatica. O cofre tecnico PG nao muda.

Anexar ao cofre uma copia desse bundle PROTEGIDO e manter backup recuperavel do
proprio cofre fora do Rigel. O utilitario de recuperacao usa esse anexo para
verificar a chave antes de instala-la. O material operacional de recuperacao e:
dump SQL atual + chave no cofre + bundle protegido + codigo/dependencias.
Nao basta guardar tudo na mesma maquina que pode ser perdida. A chave cifrante
permite recuperar criptograficamente os tokens, mas o roteiro disponibilizado
tambem exige o bundle para verificacao previa sem consultar SQL.

## Comandos preparados

Usar PowerShell interativo na conta Windows real do Sentinel, nao python -c,
pipeline, automacao de console, transcript ou console gravado para inserir chave.
Nao enviar captura de tela do prompt ou conteudo do cofre.

- manage_vm_key.py --initialize: somente ANTES da primeira carga, backend legado,
  chave/pasta ainda ausentes. Ler a chave do cofre, proteger por DPAPI e gravar o
  bundle por criacao exclusiva, sem overwrite. Nao acessa SQL nem muda backend.
- manage_vm_key.py --status: testa a copia protegida no perfil atual. Nao pede ou
  exibe chave, nao consulta VM ou banco.
- manage_vm_key.py --validate-input: testa apenas entrada e confirmacao, sem
  arquivo, DPAPI ou SQL. Nao instala a chave. Formato invalido e confirmacao
  divergente possuem codigos distintos; demais falhas indicam a etapa sem incluir
  valores digitados ou mensagens do driver/SO. Nao apagar artefatos para repetir.
- manage_vm_key.py --check-recovery: pede a chave retirada do cofre e confere o
  token portatil do bundle, SEM usar DPAPI e SEM gravar. Aceita --bundle com uma
  copia de backup; nao equivale ainda a restaurar um servidor inteiro.
- manage_vm_key.py --recover-new-profile --bundle CAMINHO: exige destino sem
  chave/pasta. Confere o token usando a chave do cofre, protege a MESMA chave sob
  o novo perfil Windows e instala bundle novo. Nao precisa do perfil antigo,
  nao recifra credenciais SQL, nao muda backend nem inicia web. Conta tecnica de
  acesso ao PostgreSQL precisa ser recuperada separadamente pelo cofre existente.

Nao ha rotacao automatica da chave. Trocar por uma chave diferente torna os dados
anteriores ilegiveis; isso exige migracao/recifragem especifica e nao e tratado
como recuperacao. Nenhum modo sobrescreve bundle existente.

## Banco e carga

038 altera apenas o mecanismo aceito por vm_runtime_acesso, mantendo grants.
Bloqueia as quatro tabelas e exige TODAS vazias, inclusive marcador. Com dados,
aborta sem converter ou remover nada. Runtime e importador padroes agora exigem
a chave recuperavel: chave ausente/invalida causa erro, sem DPAPI direto como
alternativa. Listagem de metadados continua sem acessar chave ou credenciais.

Antes do corte, testar --status e --check-recovery e guardar o bundle no cofre.
Depois da carga, conferir --check-database --check-credentials sob as contas
reais e fazer ensaio de restauracao SQL/acesso controlado. O teste unitario usa
Fernet REAL e dois wrappers de perfil simulados: demonstra recuperacao dos mesmos
blobs sem o wrapper antigo, mas nao e um ensaio de desastre do Windows/Rigel.

Perder cofre/chave e todas as suas copias significa perder as credenciais cifradas.
Administradores ou processos com acesso a memoria da aplicacao podem usar a chave;
isto nao protege contra comprometimento da conta/processo autorizado. Nao garante
DLP de texto livre, saida remota ou logs preexistentes. Preservar backup e controlar
conta, ACL e acesso ao cofre continua necessario.
