# Revisão de Acessos

A Revisão de Acessos reúne evidências de usuários, grupos e permissões dos sistemas corporativos. Pela página `/revisao-acessos` do Sentinel, o operador seleciona o escopo, acompanha a coleta e baixa os documentos de cada revisão.

## Escopo das coletas

| Área | O que consulta | Saída |
| --- | --- | --- |
| Servidores Windows | Usuários, grupos, membros e delegações do Active Directory; usuários locais e membros diretos de Administradores dos servidores | DOCX de evidências, XLSX de usuários do AD ou ambos |
| Linux | Usuários e perfis de acesso do Zabbix e Grafana | DOCX |
| ADManager Plus | Configuração de conexão com o AD e delegações administrativas | DOCX |
| Firewalls | Dispositivos e administradores do FortiManager, contas do FortiAnalyzer e firewalls regionais | DOCX |

### Active Directory e servidores

O coletor descobre o domínio e os objetos do escopo a cada execução. Consulta grupos administrativos, associações e delegações de suporte e bloqueio. A busca dos grupos de bloqueio utiliza `GGS_Bloqueio_OU_*`.

As evidências mostram o console real do PowerShell, a identificação do ambiente e a barra de tarefas com o relógio do Windows. O DOCX organiza permissões, membros e capturas por alvo. O XLSX inclui contas ativas e desativadas, nome, login, e-mail, cargo, departamento, grupos e último logon aproximado.

Na coleta visual, o inventário de servidores membros ativos é renovado no AD. Cada servidor é consultado por WinRM para listar todas as contas locais, inclusive desativadas, e os membros diretos de Administradores. Grupos do domínio não são expandidos nesse bloco. Nome e um IPv4 do servidor identificam os títulos e as evidências; interfaces virtuais são aceitas, endereços automáticos e de loopback são descartados.

A verificação da GPO informa a cobertura do acesso remoto. Servidores fora dos vínculos ou uma falha nessa verificação geram alertas; a consulta pelo inventário continua. Membros com SID não resolvido são preservados com essa identificação, sem descartar os demais membros. Consulte o [escopo técnico do AD](AD-V2.md) para detalhes e limites.

## Execução pelo Sentinel e Power Automate

A coleta AD/servidores é executada em uma sessão Windows da conta técnica, administrada pelo Power Automate Desktop em modo não assistido. O Sentinel coordena a solicitação, a reserva de execução, o progresso e os resultados.

- **Manual:** o operador autenticado solicita pelo Sentinel. O backend reserva a revisão e aciona o fluxo cloud por HTTP. O fluxo desktop recebe o identificador e executa a coleta na sessão técnica.
- **Mensal:** um fluxo cloud agendado chama o mesmo fluxo desktop com origem `Mensal` e um identificador próprio. A entrada mensal registra a revisão na mesma reserva do Sentinel, sem chamar a URL manual.

O responsável registrado nos documentos e no histórico é o solicitante autenticado. Nas mensais, a autoria é **Sentinel**. A conta técnica é usada para executar a coleta e não substitui o responsável no documento.

Linux, ADManager Plus e Firewalls utilizam os coletores web do módulo e podem ser selecionados em conjunto. Com o executor Power Automate configurado, a coleta completa de Windows deve ser solicitada separadamente dessas áreas.

### Progresso e concorrência

Só uma revisão pode ficar pendente ou em execução. A reserva é persistida em SQLite e compartilhada pelas entradas manual e mensal; pedidos simultâneos são recusados no backend.

Todos os operadores autorizados veem o mesmo progresso, solicitante, duração, etapa e eventos. Atualizar a página mantém o acompanhamento. O progresso usa os marcos enviados pelos coletores. Histórico e métricas permitem consultar resultados, duração, capturas, tentativas e comparação com a coleta anterior de mesmo escopo.

### Prioridade mensal

O agendamento mensal é no **dia 1, às 06h, no fuso de Brasília**. Novas solicitações manuais ficam bloqueadas a partir das **04h30**. Enquanto a mensal estiver ativa, a reserva continua impedindo outra execução.

Uma mensal encerrada libera os pedidos. Se ela não iniciar até **06h30**, a janela é liberada e a ausência de início gera um aviso. A conferência ocorre no servidor, inclusive para páginas abertas antes do horário de bloqueio.

### Sessão gráfica

O executor verifica as sessões RDP antes de acionar a coleta. Uma sessão desconectada da conta técnica pode ser reutilizada pelo Power Automate; uma sessão ativa ou conflitante exige tratamento antes do início.

Se o limite de conexões estiver ocupado, os operadores recebem um aviso com o nome do solicitante e podem responder **Sim** ou **Não** em até 90 segundos. Um aceite autoriza desconectar aquela conexão após três minutos. A identidade e a sessão são conferidas novamente antes da ação; basta liberar uma vaga. O processo não faz logoff dos operadores.

A coleta utiliza um bloqueio de desktop compartilhado pelos processos do módulo. Outros processos precisam adotar esse mesmo bloqueio para participar dessa coordenação.

## Resultados e interrupção

Uma revisão pode terminar com sucesso, com alertas, com falha, cancelada ou interrompida. Pendências de consulta do AD/servidores permitem disponibilizar os documentos gerados, mas mantêm a revisão **não aprovada**, com os alertas reunidos ao final do relatório.

O painel apresenta mensagens de orientação e códigos de erro. Os logs técnicos registram a etapa e o motivo disponível. Falhas de uma consulta não descartam automaticamente os resultados dos outros alvos.

A interrupção pelo painel solicita o encerramento da revisão e das áreas restantes. Um supervisor independente aplica o limite global de execução, de uma hora por padrão, e acompanha o término. Processos do coletor são identificados pelo PID, instante de criação e revisão antes de um encerramento forçado. Outras sessões RDP e processos externos não são alvos dessa ação.

Se o término não puder ser confirmado, a reserva permanece protegida e exige intervenção. Perda de comunicação do navegador não é tratada como confirmação de encerramento. Cancelar apenas o fluxo cloud também não garante o término imediato do processo local; o supervisor continua responsável por verificar a execução.

## Documentos, evidências e histórico

Os documentos usam a logo do projeto e classificação **Restrita**. O rodapé identifica o responsável e o horário da coleta. Gerar os documentos novamente preserva esses dados.

O download reúne os documentos disponíveis da revisão em um ZIP, sem incluir configurações, modelos, cofre ou logs técnicos. Resultados com alertas continuam identificados como tal no histórico.

Os arquivos ficam em `instance/access_review/dados/documentos/`:

```text
2026/
  Jan/
  Fev/
  Mar/
    Revisão Windows/
      <ID da revisão>/
    Revisão Linux/
      <ID da revisão>/
  ...
  Dez/
2027/
...
RevisoesManuais/
  <ID da revisão>/
```

As mensais são organizadas por ano, mês e sistema e permanecem no histórico sem expiração automática. As manuais ficam em `RevisoesManuais`, sem divisão por data, e são removidas **45 dias após o encerramento**.

A manutenção diária remove os documentos, capturas, arquivos de recuperação e registros associados às manuais vencidas. Execuções ativas e registros cuja origem não pode ser confirmada são preservados. Falhas de limpeza ficam registradas para nova tentativa.

Quando a coleta foi preservada e a montagem falhou, **Gerar documentos novamente** reutiliza os insumos, confere sua integridade e trabalha em uma pasta isolada. Não consulta novamente os sistemas. Os hashes SHA-256 permitem conferir integridade; não constituem assinatura digital.

## Preparação e configuração

O módulo utiliza o Python e as dependências do `requirements.txt` do Sentinel. Não instala pacotes durante as coletas. Na raiz do projeto, com esse ambiente Python:

```powershell
python -m services.access_review_v1.setup
```

A preparação cria a estrutura e copia exemplos apenas quando ausentes. Os arquivos preenchidos ficam em `instance/access_review/`:

| Local | Configuração |
| --- | --- |
| `config/auditorias.json` | Áreas, tentativas, limites e limpeza de capturas |
| `config/linux.json` | URLs e navegador de Zabbix/Grafana |
| `config/admanager.json` | URL e navegador do ADManager Plus |
| `config/firewalls.json` | Acessos e ADOMs do FortiManager/FortiAnalyzer |
| `config/notifications.json` | Notificações do módulo |
| `credentials/credentials.json` | Referências de acesso, sem senhas |
| `modelos/` | Modelos DOCX de Linux, ADManager e Firewalls |

O coletor AD gera seu próprio DOCX e dispensa modelo externo.

### Credenciais e identidades

O cadastro solicita usuário e senha com entrada oculta:

```powershell
python -m services.access_review_v1.configure_credentials ad
```

Para usar janela com usuario visivel, senha mascarada e botao **Colar**, execute:

```powershell
python -m services.access_review_v1.configure_credentials ad --gui
python -m services.access_review_v1.configure_credentials zabbix --gui
```

A janela requer Tkinter e uma sessao grafica. Se nao abrir, o comando falha sem
gravar e sem voltar automaticamente a outro modo de entrada. Cancelar nao abre
o cofre. O cadastro atualiza as referencias do sistema selecionado e rele os
valores para confirmar a gravacao, sem exibir usuario ou senha no resultado.
Isso nao testa autenticacao nem dispara coleta. Nao passe senhas em argumentos,
codigo `-c`, historico de comandos ou arquivos temporarios. O botao Colar acessa
a area de transferencia apenas quando acionado; limpe seu historico depois.

Os outros identificadores são `zabbix`, `grafana`, `admanager`, `fortianalyzer` e `fortimanager`. Os segredos são protegidos por **DPAPI CurrentUser**, vinculado à identidade Windows que os cadastrou.

O acesso AD usa um cofre separado por SID em `.credentials/access-review-ad/<SID>/secrets.json`. O cadastro deve ser feito tanto pela conta Windows do backend quanto pela conta técnica usada no desktop flow. Cada identidade mantém seu próprio arquivo protegido; cadastrar uma não substitui o cadastro da outra. As ACLs devem permitir à conta técnica alterar apenas seu diretório de cofre e os diretórios de dados necessários.

Para a chamada manual ao Power Automate, o backend usa uma URL assinada cadastrada com entrada oculta:

```powershell
python -m services.access_review_v1.configure_automate sas
```

Para colagem em janela com campo mascarado e botao Colar:

```powershell
python -m services.access_review_v1.configure_automate sas --gui
```

O cadastro valida o formato e confirma a leitura no cofre, sem chamar o fluxo.
Cancelar nao grava acesso. A URL deve ser colada integralmente, sem aspas,
espacos ou Markdown; entradas invalidas nao sao corrigidas automaticamente.
`--gui` nao pode ser combinado com `test-sas`, que executa uma chamada HTTP.

Essa URL permanece no cofre do dono do backend e não deve aparecer em código, argumentos, logs ou no navegador do Sentinel. A conta técnica não precisa lê-la. Copiar arquivos de cofre para outra identidade não transfere a capacidade de descriptografá-los.

### Configuração do executor AD

O processo do backend deve receber estas configurações, sem segredos:

```text
SENTINEL_AD_EXECUTOR=power_automate
SENTINEL_AUTOMATE_AUTH=sas
SENTINEL_AUTOMATE_WINDOWS_ACCOUNT=DOMINIO\conta.tecnica
```

O desktop flow recebe `ExecutionId` e `Origem` (`Manual` ou `Mensal`) e chama `automation/Executar-PAD.ps1` com o caminho explícito do Python do Sentinel. O iniciador seleciona a entrada correspondente e devolve o código de saída: `0` para término normal ou cancelamento tratado, `2` para conclusão com alertas e outros códigos para falhas.

O fluxo manual encaminha o identificador recebido pelo gatilho HTTP; o mensal gera seu identificador uma única vez. A origem mensal pertence à configuração confiável do fluxo agendado, não ao pedido enviado pelo navegador.

## Requisitos de acesso e segurança

- Windows com PowerShell 5.1, módulos ActiveDirectory e GroupPolicy e acesso de consulta ao domínio.
- Power Automate Desktop e Machine Runtime registrados, conexão Windows da conta técnica e capacidade de RPA não assistido disponível.
- Direito de logon RDP no coletor e vaga de sessão para a conta técnica. As evidências exigem um desktop disponível durante as capturas.
- WinRM autorizado do coletor aos servidores do escopo e permissões para consultar contas locais e Administradores.
- Permissões WTS de consulta, envio de mensagens e desconexão para o processo responsável pelos avisos.
- Leitura do código/Python e alteração nos diretórios de dados, runtime e banco SQLite, incluindo seus arquivos auxiliares.
- Microsoft Edge e acessos de leitura aos sistemas web; modelos preenchidos para as áreas que os utilizam.
- Autenticação e autorização no Sentinel, proteção CSRF e ACLs NTFS para configurações, cofres e resultados.

As capturas incluem o desktop, portanto a sessão deve ser dedicada à coleta. A conta técnica pode aparecer nos dados auditados se pertencer a algum grupo consultado. Validar a estrutura dos documentos não substitui conferir a qualidade visual das evidências.

## Referências e testes

- [AD V2: funcionamento e escopo](AD-V2.md).
- [Coletor AD: execução e resultados](automation/ad_v2/LEIA-ME.md).
- [Revisão de segurança](SECURITY_REVIEW.md).

Os testes automatizados usam dados sintéticos e cobrem coleta, autoria, reserva, sessão, cancelamento, documentos e retenção. Na raiz do repositório:

```powershell
python -m unittest discover -s tests/unit -p "access_review*test.py"
git diff --check
```

Permissões do ambiente, comportamento da sessão não assistida e qualidade das capturas exigem validação no Windows de destino.

## Futuras melhorias

- Classificar contas como CLT, Terceiro ou Genérico a partir de uma fonte corporativa confirmada para esse vínculo.
