# Preparação do monitoramento de contas no AD

O pacote consolidado processa autenticações, gera avisos e acompanha bloqueios,
confirmando o estado no AD após 65 minutos. A função é ativada por
`--account-scope`; sem esse parâmetro o worker continua no fluxo de grupos.
As regras e consultas de leitura estão em [MONITORAMENTO_CONTAS.md](MONITORAMENTO_CONTAS.md).
A interface aprovada foi integrada ao Sentinel e possui uma instância local
isolada para homologação com eventos sintéticos, conforme MONITORAMENTO_CONTAS.md.
Não execute testes de senha em contas de produção para validar a coleta.

## Ponto de retomada — 16/11/2026

Conforme informado pelo responsável, a instalação no Rigel foi concluída até o
**passo 4: criação da assinatura `AlertAD-Autenticacoes`**.
Retomar pelo **passo 5: conferir/configurar a auditoria nas fontes**.
Depois, configurar a tarefa de sincronização a cada cinco minutos (passo 6) e
validar a atualização do inventário e o recebimento de eventos (passo 7).
Atualização informada pelo responsável em 16/11/2026: recebimento confirmado dos
eventos **4771, 4776, 4625, 4624 e 4768**. Ainda não foram observados **4740**
(bloqueio) e **4767** (desbloqueio explícito). A ausência desses dois eventos,
sem uma ocorrência correspondente confirmada, não demonstra falha de coleta.
Atualização de 17/11/2026: tarefa de sincronização criada como
`AlertAD-AuthenticationMonitor`, com uma execução manual concluída em `0x0`.
A repetição automática ainda precisa ser observada. A conferência da auditoria
e a validação dos eventos 4740/4767 foram adiadas a pedido do responsável.

Instalação informada do worker no Rigel:

- Aplicação: `C:\Automacao\services\alertad_v1`.
- Banco: `C:\ProgramData\Sentinel\AlertAD\data\alertad.db`.
- Configuração: `C:\ProgramData\Sentinel\AlertAD\config\settings.prod.json`.
- Ambiente Sentinel: `C:\Automacao\environment.json`.
- Log: `C:\ProgramData\Sentinel\AlertAD\logs\alertad.jsonl`.

Mapeamento confirmado pelo responsável em 17/11/2026:

| Tarefa | Aplicação/script | Banco |
| --- | --- | --- |
| AlertAD-AuthenticationMonitor | C:\AlertAD-Test\contas-escopo\Sincronizar-AlertAD-Autenticacoes.ps1 | Não usa SQLite |
| AlertAD-HML-Continuous | C:\AlertAD-Test\app\scripts\run_worker.ps1 | C:\AlertAD-Test\data\coleta-smoke.db |
| AlertAD-HML-Smoke | C:\AlertAD-Test\app\scripts\run_worker.ps1 | C:\AlertAD-Test\data\coleta-smoke.db |
| AlertAD-Production | C:\Automacao\services\alertad_v1\scripts\run_worker.ps1 | C:\ProgramData\Sentinel\AlertAD\data\alertad.db |

Produção e homologação usam instalações e bancos distintos. As duas tarefas de
homologação compartilham um banco e não devem executar simultaneamente. Próximo
passo: preservar a instalação e banco de homologação, então validar a atualização
nessa instalação antes de alterar a produção. O launcher atualizado importa
`core` do Sentinel; na cópia independente de homologação, assegurar que
`C:\Automacao` esteja no PYTHONPATH do processo de teste.

Em 17/11/2026 o responsável confirmou a conclusão do backup de homologação.
Depois da atualização, o teste manual Smoke com `-AccountScope -DryRun -Once`
terminou com código 0. O status confirmou esquema 6, modo `dry_run`, 75 eventos
anteriores preservados, nenhuma entrega pendente/falha ou ocorrência aberta e
zero contas com bloqueio registrado. O ciclo não leu novos eventos elegíveis.
Em seguida, a tarefa `AlertAD-HML-Continuous` foi confirmada em `Running`, com
resultado `0x41301` e última execução em 17/11/2026 às 08:36:36. Os logs enviados
mostraram ciclos a cada dez segundos sem falhas registradas. Execução contínua
inicial validada; o teste funcional com bloqueio e desbloqueio segue adiado.
Próximo passo: preparar backup e atualização controlada da instalação de produção.

O responsável confirmou em 17/11/2026 a conclusão do backup do código e do banco
de produção. Pacote conferido contra os fontes testados; parada, instalação e
reinício da produção ainda não foram confirmados. Por decisão do responsável,
a alteração da tarefa de produção e a troca de identidade ficam para depois.
O próximo pacote de homologação reúne todo o processamento no mesmo worker.

Em 17/11/2026 foi implementada no worker a reconciliação após 65 minutos do
bloqueio confirmado por 4740, com prazo persistido e tentativas a cada cinco
minutos enquanto a confirmação estiver pendente. A instalação em produção e a
homologação funcional dos bloqueios ainda estão
pendentes. O Smoke inicial da nova versão já passou em homologação. O
sincronizador WEF não executa as verificações de bloqueio.

## Escopo automático

O script `scripts/Sincronizar-AlertAD-Autenticacoes.ps1` consulta:

- Somente usuários ativos (`Enabled = true`) da
  `OU=Usuarios de Sistemas,OU=Galaxia,DC=Galaxia,DC=local`, incluindo sub-OUs.
- Membros diretos e indiretos dos grupos administrativos identificados por SID:
  Domain Admins, Schema Admins, Enterprise Admins, Group Policy Creator Owners,
  Key Admins, Enterprise Key Admins, Administrators, Account Operators,
  Server Operators, Print Operators, Backup Operators e Replicator.
- Membros dos grupos de segurança com nome iniciado por `GGS_Suporte`.
- Usuários cujo grupo primário seja um dos grupos administrativos do domínio.

A união é feita por SID. `logistica01`, `logistica02` e `logistica03` são sempre
excluídas, mesmo que apareçam em algum desses grupos. Não se usa o Pager como filtro.
O critério de conta ativa também vale para todos os grupos administrativos e
grupos primários. Contas desabilitadas saem do filtro na próxima sincronização
bem-sucedida, após a propagação WEF. Uma conta bloqueada por falhas de senha
continua habilitada no AD e permanece no monitoramento.

Isso cobre os grupos acima. Não é uma descoberta universal de permissões:
delegações em OUs, outros grupos personalizados, permissões em aplicações e
administradores locais de servidores exigem levantamento próprio.

## Assinaturas e arquivos

O script lê `AlertasAD_GruposDeRisco` no coletor e cria uma assinatura independente,
`AlertAD-Autenticacoes`, conservando os computadores autorizados, o canal de
destino, o transporte e os demais parâmetros da original. A original não é
alterada. Se a nova já existir, somente seu filtro é atualizado quando mudar.
Alterações posteriores na ACL da original não são copiadas automaticamente para
uma nova assinatura já existente.

Pasta de saída padrão: `C:\AlertAD-Test\contas-escopo`.

| Arquivo | Função |
| --- | --- |
| `AlertAD-Autenticacoes.xml` | Configuração gerada; em atualização contém a configuração atual com o novo filtro. |
| `contas-escopo.previa.json` | Último inventário consultado, mesmo antes da aplicação. |
| `contas-escopo.json` | Inventário confirmado após o comando WEC aceitar o filtro, ou confirmar que já é igual. |

Uma confirmação do coletor não confirma que todos os DCs receberam o filtro.
Erros de consulta ao AD, OU vazia, ausência de grupos administrativos e membros de
outro domínio não resolvidos interrompem o processo antes de alterar o WEC. Em
falha de aplicação, o inventário efetivo anterior é preservado; a prévia e o XML
podem conter uma proposta ainda não aplicada. Não use esses dois como escopo efetivo.

## Executar no Rigel

Requisitos: Windows PowerShell 5.1, módulo ActiveDirectory/ADWS, serviço Windows
Event Collector em execução e a assinatura original existente. A identidade da
tarefa precisa ler as OUs e membros dos grupos e administrar o WEC no Rigel. Não
é necessário conceder Domain Admin apenas para esta rotina. Restrinja escrita na
pasta à equipe responsável e à identidade da tarefa: o script será executado com
permissões administrativas locais.

Copie o script versionado para
`C:\AlertAD-Test\contas-escopo\Sincronizar-AlertAD-Autenticacoes.ps1` no Rigel.
Em PowerShell elevado, gere primeiro a prévia:

```powershell
& 'C:\AlertAD-Test\contas-escopo\Sincronizar-AlertAD-Autenticacoes.ps1'

Get-Content -Raw 'C:\AlertAD-Test\contas-escopo\contas-escopo.previa.json' |
    ConvertFrom-Json | Select-Object -ExpandProperty contas |
    Format-Table SamAccountName, Enabled, UserPrincipalName
```

Revise a lista, especialmente a presença da conta administrativa Duilio e a
ausência das três contas de logística. Depois aplique:

```powershell
& 'C:\AlertAD-Test\contas-escopo\Sincronizar-AlertAD-Autenticacoes.ps1' -Aplicar

wecutil gs AlertAD-Autenticacoes /f:xml
wecutil gr AlertAD-Autenticacoes
```

Sem `-Aplicar`, o script só consulta e gera arquivos. A aplicação é recusada fora
do host `RIGEL`. Não apaga assinaturas nem limpa o Event Log.

Configure uma tarefa no Agendador do Rigel:

- Programa: `C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe`.
- Argumentos: `-NoProfile -NonInteractive -File "C:\AlertAD-Test\contas-escopo\Sincronizar-AlertAD-Autenticacoes.ps1" -Aplicar`.
- Repetir a cada **5 minutos**, indefinidamente, com execução independente de login.
- Executar com privilégios mais altos, sob a identidade aprovada para essa rotina.
- Em “Se a tarefa já estiver em execução”, escolher **Não iniciar uma nova instância**.
- Acompanhar o resultado da tarefa e a data `consultadoEmUtc` do inventário efetivo.

Não execute outra sincronização manual enquanto a tarefa estiver rodando. Uma
conta nova entra após a próxima consulta bem-sucedida e a propagação WEF; eventos
anteriores à entrada no filtro não têm recuperação garantida. A remoção da lista
também depende dessa propagação. O filtro evita encaminhamento fora do escopo,
mas não reduz a geração dos eventos no Security dos computadores de origem.

## Eventos e cobertura

| Eventos | Finalidade | Origem relevante |
| --- | --- | --- |
| 4768 / 4771 | Solicitação de TGT Kerberos e falhas de pré-autenticação | DC que processa a autenticação |
| 4776 | Validação de credenciais NTLM, com sucesso ou falha | DC para contas de domínio |
| 4740 / 4767 | Bloqueio e desbloqueio explícito de conta | DC que registra a ação |
| 4624 / 4625 | Logon aceito ou recusado | Computador em que o logon é processado |

Habilite as subcategorias de auditoria correspondentes nos computadores de
origem: Kerberos Authentication Service (sucesso/falha), Credential Validation
(sucesso/falha), User Account Management (sucesso), Logon (sucesso/falha) e
Account Lockout (falha). A assinatura não ativa essas políticas.

O filtro utiliza SID quando disponível e nomes SAM/UPN/alias para eventos que não
trazem SID utilizável. Em 4624/4625, o SAM precisa vir acompanhado do domínio;
também são aceitos UPN e `DOMINIO\SAM`. Os seletores são divididos para limitar
o tamanho de cada expressão XPath.

**Limites que precisam de homologação:**

- Só há eventos dos computadores autorizados na assinatura original e configurados
  como fontes WEF. Coletar apenas DCs não cobre todos os 4624/4625 das estações e
  servidores de destino.
- XPath do Windows compara nomes com distinção de caixa. São geradas as formas
  original, minúscula e maiúscula. Escritas com outras combinações podem escapar
  de eventos sem SID; não se deve anunciar captura de absolutamente toda tentativa.
- O filtro não consulta AD em tempo real. Renomeações e novas contas têm a janela
  de atualização descrita acima.
- O teste local usa XPath XML e serviços simulados. A aceitação pelo mecanismo de
  eventos do Windows e o tamanho total da consulta precisam ser validados nos DCs
  reais com `wecutil gr` e eventos autorizados de uma conta de homologação.
- Os parâmetros de entrega vêm da assinatura original. A latência de 30 segundos
  fornecida pode entregar avisos preventivos e críticos juntos.

## Regras para o próximo passo do AlertAD

A política informada é de três falhas, janela de observação de uma hora e duração
de bloqueio de uma hora. A implementação deverá separar o total diário da
sequência de falhas da política, aplicar aviso em duas falhas e criticidade em
três ou mais, sem duplicar uma tentativa representada por eventos diferentes.
Políticas granulares por usuário precisam ser verificadas na homologação.

A tag de bloqueio exige evidência: 4740 ou estado atual `LockedOut` do AD.
Três registros sozinhos não comprovam bloqueio. Falhas com status `0xC0000234`
em 4625/4776 identificam conta bloqueada; 4771 com `0x12` sozinho é ambíguo.
4767 indica desbloqueio explícito; a ausência dele não prova que o bloqueio continua,
pois pode expirar automaticamente. O sincronizador não calcula esses estados;
o worker atualizado acompanha 4740/4767 e consulta o estado atual do AD.
4625/4776 com rejeição por bloqueio entram como evidência da tentativa rejeitada,
sem substituir a confirmação do estado atual da conta. A contagem de falhas
faz parte do pacote consolidado, conforme MONITORAMENTO_CONTAS.md.

### Verificação após 65 minutos

Atualização da regra em 18/11/2026: limitar o ciclo à consulta inicial e duas
consultas extras, separadas por cinco minutos. Falhas de comunicação também
consomem tentativas, mantendo o último estado sem presumir desbloqueio.
O limite persiste após reinício e é reiniciado por um novo bloqueio confirmado.
Ao esgotar as consultas, suspender novas verificações desse bloqueio e preservar
o estado/erro para análise. O responsável dispensou a observação real dos 65
minutos como etapa de homologação; isso não equivale a confirmar desbloqueio.

- Agendar por conta/SID a primeira consulta para 65 minutos após o horário do
  bloqueio confirmado, não após cada tentativa recusada enquanto ela estiver bloqueada.
- Persistir o prazo e a identificação do bloqueio no SQLite, para sobreviver ao
  reinício do worker. Processar verificações vencidas ao retomar.
- Consultar `LockedOut` via Get-ADUser/ADWS, sem reutilizar um resultado de cache
  anterior ao prazo. Usar uma fonte de AD definida para a verificação e registrar
  o instante da consulta.
- Se `LockedOut = false`, registrar "desbloqueio confirmado por consulta ao AD".
  A consulta não determina o instante exato nem prova que o desbloqueio foi
  automático; não criar um evento Windows 4767 fictício.
- Se `LockedOut = true`, conservar o bloqueio e repetir a consulta após cinco
  minutos, respeitando o máximo de duas consultas extras. Se o AD estiver
  indisponível, manter o último estado conhecido e registrar a falha,
  respeitando o mesmo limite de três consultas no total.
- Um novo bloqueio confirmado reinicia o prazo desse novo bloqueio. Uma resposta
  de consulta do bloqueio anterior não pode sobrescrever o estado mais recente.
  Eventos duplicados não devem adiar a consulta.
- Um 4767 encerra o bloqueio ao qual se refere, sem esperar os 65 minutos; eventos
  atrasados não podem encerrar um bloqueio posterior.
- O tempo decorrido nunca basta para marcar a conta como desbloqueada. Esse
  monitoramento somente consulta o AD: não executa `Unlock-ADAccount`.

Testar a fronteira dos 65 minutos, confirmação positiva/negativa, indisponibilidade,
reinício, eventos duplicados/atrasados e novo bloqueio durante uma consulta.

### Ativar a verificação no worker

1. Confirmar o inventário efetivo e o agendamento do sincronizador (passo 6).
   A conferência da auditoria e o teste de 4740/4767 foram adiados pelo responsável;
   a atualização pode prosseguir, mas a homologação do novo fluxo fica pendente.
2. Parar a tarefa/serviço do worker antes de atualizar os arquivos do pacote
   `services/alertad_v1`. Preservar configurações, banco, logs e cache locais.
   Com o worker parado, fazer uma cópia do SQLite para backup.
3. Atualizar o pacote do worker e o consumidor AlertAD do Sentinel juntos:
   esta versão migra o SQLite de esquema 5 ou 6 para 7, adicionando o
   monitoramento de autenticações ao acompanhamento de bloqueios. Um consumidor da versão anterior
   recusa o esquema 7; a migração não tem reversão automática. Para voltar à
   versão anterior, usar também o backup anterior do banco.
4. Na ação existente que usa `scripts/run_worker.ps1`, adicionar:

   ```text
   -AccountScope "C:\AlertAD-Test\contas-escopo\contas-escopo.json"
   ```

   Se a ação chama diretamente `alertad.py worker`, adicionar:

   ```text
   --account-scope "C:\AlertAD-Test\contas-escopo\contas-escopo.json"
   ```

   Usar o inventário efetivo, não o arquivo `.previa.json`. Conservar os outros
   argumentos do worker, inclusive banco, settings, ambiente e logs.
   **Não adicionar `--initialize-at-end` ao worker existente.** O checkpoint
   continua no SQLite e não deve ser reinicializado.
5. Reiniciar a tarefa/serviço. A função verifica até 20 contas por ciclo, a partir
   de 65 minutos do evento, conforme o intervalo de polling e a fila de trabalho.
   Não há um processo PowerShell dormindo por 65 minutos.
6. Consultar o comando `status` já existente para acompanhar
   `scheduled_lockout_checks` e `unconfirmed_lockout_checks`. O histórico guarda
   `ad_unlocked` para confirmação por consulta; não cria um 4767 fictício nem
   afirma que o desbloqueio foi automático ou informa um instante exato desconhecido.

A consulta reutiliza o cliente PowerShell/ADWS, sem cache de estado: usa
`directory.server` quando definido e, caso contrário, descobre o PDC Emulator.
Falhas e contas não encontradas não são interpretadas como desbloqueio. Eventos
4740/4767 sem SID de domínio válido são registrados como inválidos, sem consulta
por nome ambíguo. Somente SIDs ativos presentes no inventário entram no novo fluxo.

O inventário é relido a cada ciclo. Se ficar ilegível ou inválido, o worker pausa
a coleta sem avançar o checkpoint e registra `account_scope_unavailable`, até
que o arquivo seja corrigido. Ao sair do escopo, uma conta deixa de ser consultada;
seu último estado permanece histórico, com `out_of_scope` e sem próxima consulta.

Não é garantida a recuperação de 4740/4767 anteriores à posição do checkpoint
existente. O pacote consolidado envia alertas pela fila Graph existente e fornece
consultas de leitura para o histórico e a lista de contas. A tela usa essas
consultas na aba Active Directory, mantendo Fortinet em área e histórico próprios.

## Troca da identidade Windows de execução

Revisão de código em 17/11/2026: a mudança do usuário da tarefa não exige alterar
o modelo de dados, mas pode impedir a operação por dependências da identidade.
O ambiente do Sentinel resolve referências do cofre padrão, que usa DPAPI
CurrentUser. Se o cofre do Rigel foi protegido sob outra conta, conceder acesso
ao arquivo não basta para descriptografar seus segredos. Não reproteger um cofre
compartilhado indiscriminadamente: isso pode afetar outros processos do Sentinel.

Os destinatários e o caminho do cache Teams são obtidos de variáveis de ambiente;
o argumento SentinelEnvironmentFile fornece apenas os campos Graph mapeados,
não substitui toda a configuração específica do AlertAD. O cache MSAL deste
cliente é serializado em arquivo, sem criptografia DPAPI própria: exige acesso
de leitura e atualização e deve corresponder ao remetente configurado. A troca
do usuário Windows não troca automaticamente a identidade Microsoft 365.

Também precisam ser validados Event Log, consultas ADWS, permissões das pastas
SQLite/log/cache, direito de logon em lote e acesso ao inventário efetivo. O
Smoke dry-run não constrói os notificadores Graph nem testa envios. Situação:
impactos revisados no código; acesso efetivo e autenticação sob a nova conta
no Rigel ainda não validados. Não tratar a migração de identidade como aprovada
apenas pelo sucesso do Smoke anterior.

## Teste local sem AD ou WEC

```powershell
powershell.exe -NoProfile -File .\services\alertad_v1\tests\manual\authentication_subscription_test.ps1
```

O teste usa contas e ACL sintéticas e verifica escopo, exclusões, deduplicação,
grupo primário, seleção dos eventos, prévia, criação, atualização, lista sem
mudanças e preservação do inventário efetivo em falhas.

Referências: [wecutil](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/wecutil),
[auditoria avançada](https://learn.microsoft.com/en-us/windows-server/identity/ad-ds/plan/security-best-practices/advanced-audit-policy-configuration),
[limites de XPath de eventos](https://learn.microsoft.com/en-us/windows/win32/wes/queryschema-querytype-complextype).

## Fonte de encaminhamento

A seleção dos DCs que encaminham eventos é administrada nas subscriptions pelo
responsável do ambiente. A cobertura das regionais pelo DC selecionado precisa
ser confirmada na infraestrutura; não é inferida pelo monitor.

Não foi adicionado filtro por nome de DC no worker nem nas consultas da tela.
O worker continua lendo o canal ForwardedEvents e preservando o Computer original
dos eventos. Histórico SQLite e eventos já recebidos no coletor não são apagados
pela mudança de subscription; portanto, períodos anteriores podem conter as três
fontes. Não reinicializar checkpoints para aplicar essa alteração.

Na versão local, o sincronizador de contas atualiza apenas a Query quando a
assinatura AlertAD-Autenticacoes já existe, preservando sua configuração atual.
Se precisar criar a assinatura novamente, ele herda a configuração da assinatura
base; nesse caso, conferir novamente o escopo de encaminhamento. Não há evidência
local suficiente para afirmar como políticas externas administram as subscriptions.
