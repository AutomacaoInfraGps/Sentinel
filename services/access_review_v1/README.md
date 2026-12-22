# Revisão de Acessos

Reúne evidências de usuários, grupos e permissões dos sistemas corporativos. Na página `/revisao-acessos` do Sentinel, o operador define o escopo, acompanha a execução e baixa os documentos.

## Coletas

| Área | Escopo | Documentos |
| --- | --- | --- |
| Servidores Windows | Grupos, membros e permissões do AD; usuários locais e membros diretos de Administradores dos servidores | DOCX de evidências, XLSX de usuários do AD ou ambos |
| Linux | Usuários e perfis de acesso do Zabbix e Grafana | DOCX |
| ADManager Plus | Configuração de conexão com o AD e delegações administrativas | DOCX |
| Firewalls | Dispositivos, contas e administradores dos sistemas de gerenciamento e firewalls regionais | DOCX |

O inventário Windows é consultado no AD a cada execução. O WinRM retorna todas as contas locais, inclusive desativadas, e os membros diretos de Administradores. A cobertura da GPO é informativa: falhas nessa verificação geram alertas e permitem continuar a consulta. SIDs não resolvidos são preservados para conferência.

Um menu expansível apresenta os servidores cadastrados no Sentinel, excluindo os identificados como Linux e suas distribuições. Há busca e seleção individual. O botão marca todos quando a seleção está vazia ou parcial e desmarca quando completa, inclusive os itens ocultos pela busca. Nenhum marcado mantém somente a coleta do AD. A seleção é conferida contra o inventário atualizado antes do WinRM e não altera os grupos, permissões ou usuários do XLSX.

As evidências Windows mostram o console real do PowerShell, a identificação do ambiente e o relógio da barra de tarefas. Nome e IPv4 identificam os servidores nas capturas e no documento. O XLSX reúne contas ativas e desativadas, dados cadastrais, grupos e último logon aproximado. Consulte o [escopo técnico do AD](AD-V2.md) para os critérios e limites dessas consultas.

## Execução e acompanhamento

As coletas completas utilizam uma sessão Windows da conta técnica, administrada pelo Power Automate Desktop em modo não assistido. As áreas podem rodar isoladamente ou em lote, com coordenação das capturas para evitar disputa pelo desktop.

- **Manual:** o usuário autenticado solicita pelo Sentinel. O backend reserva a execução e chama o fluxo cloud por HTTP autenticado. Documentos e histórico identificam o solicitante.
- **Mensal:** um fluxo cloud agendado chama o mesmo desktop flow com origem `Mensal`. O escopo vem das áreas habilitadas em `config/auditorias.json`, inclui todos os servidores elegíveis e registra autoria **Sentinel**.

O agendamento é no **dia 1, às 06h, em Brasília**. Novos pedidos manuais ficam bloqueados a partir das **04h30**. A conclusão da mensal libera os pedidos; se ela não iniciar até **06h30**, a janela é liberada e a ausência de início gera um aviso. A reserva compartilhada em SQLite permite apenas uma revisão pendente ou em execução.

Quando faltam vagas RDP, o executor apresenta um aviso com o solicitante. Cada operador tem 90 segundos para responder. Um aceite autoriza desconectar a conexão após três minutos, com nova conferência da identidade e da sessão. Basta liberar uma vaga; o procedimento preserva o login do operador sem executar logoff.

Todos os usuários autorizados veem o mesmo progresso, solicitante, etapa, duração e log em tempo real. Na coleta Windows, a barra acompanha as capturas salvas em relação ao plano, reservando o final para montagem e validação. Consultas anteriores ao plano são identificadas por etapa.

Os eventos informam inventário, grupos, usuários, regionais, GPO, consultas por servidor e capturas. Um aviso por minuto registra o tempo sem novo marco; após três minutos, `COLLECTOR_WAITING` indica espera prolongada, sem afirmar travamento. Os logs técnicos incluem códigos, operação e tipo de falha, sem mensagens brutas de exceções ou credenciais.

## Resultados e interrupção

A revisão pode terminar com sucesso, alertas, falha, cancelamento ou interrupção. Pendências do AD e dos servidores podem disponibilizar documentos com os alertas reunidos ao final, mantendo a revisão **não aprovada**.

O painel solicita o encerramento da revisão e das áreas restantes. Um supervisor independente aplica o limite global, de uma hora por padrão, e acompanha os processos identificados pela execução. Cancelar apenas o fluxo cloud não garante o encerramento imediato do processo Windows. Se o término não puder ser confirmado, a reserva permanece protegida e exige intervenção.

Quando a coleta foi preservada e a montagem falhou, **Gerar documentos novamente** reutiliza os insumos e verifica sua integridade, sem consultar os sistemas novamente. Os hashes SHA-256 permitem conferir integridade; não constituem assinatura digital.

## Documentos e armazenamento

Os documentos usam a logo do projeto e classificação **Restrita**. O rodapé identifica o responsável e o horário da coleta, preservados nas remontagens.

Os arquivos finais ficam em `instance/access_review/dados/documentos/`:

```text
2027/
  Jan/
    Servidores Windows/
      Windows_RevisaoMensal_20270101.docx
      Windows_RevisaoMensal_20270101.xlsx
    Linux/
      Linux_RevisaoMensal_20270101.docx
    Firewall/
      Firewall_RevisaoMensal_20270101.docx
    ADManager/
      ADManager_RevisaoMensal_20270101.docx
  Fev/
  ...
RevisoesManuais/
  <ID>_AAAAMMDD_HHMM.zip
```

O ZIP manual contém documentos com nomes de sistema, como `Windows.docx`, `Windows.xlsx`, `Linux.docx`, `Firewall.docx` e `ADManager.docx`, conforme o escopo. Os nomes usam o início da revisão em Brasília. Reexecuções mensais do mesmo sistema e dia recebem um identificador adicional para preservar as anteriores.

As mensais permanecem no histórico sem expiração automática. As manuais são removidas **45 dias após o encerramento**, incluindo documentos, capturas, recuperação, logs e registros associados. Execuções ativas e origens não confirmadas são preservadas. Capturas, índices e arquivos de trabalho ficam separados em caminhos curtos de `runtime`.

O download permite escolher as áreas disponíveis e reúne somente os documentos. Configurações, cofres, modelos e logs técnicos ficam fora do ZIP.

### Publicação mensal no SharePoint

As mensais podem preparar uma fila de publicação para o conector SharePoint do Power Automate Desktop. Os documentos locais permanecem preservados. A fila contém somente DOCX/XLSX registrados, com integridade conferida por SHA-256; manuais e revisões canceladas ou sem documentos não são publicadas.

O destino segue ano, mês e sistema. Os nomes remotos acrescentam o ID da execução para preservar revisões distintas. Uma cópia baixada pelo conector é conferida antes de registrar cada confirmação. Falhas deixam o envio pendente no log, sem repetir a coleta nem alterar seu resultado. Consulte a [configuração de publicação](SHAREPOINT.md).

## Configuração

O módulo utiliza o Python e as dependências do `requirements.txt` do Sentinel. Para preparar a instância, execute na raiz do projeto:

```powershell
python -m services.access_review_v1.setup
```

A preparação cria os diretórios e copia exemplos ausentes. Preencha em `instance/access_review/`:

| Local | Conteúdo |
| --- | --- |
| `config/auditorias.json` | Áreas habilitadas, tentativas, limites e limpeza de capturas |
| `config/linux.json` | URLs e navegador de Zabbix/Grafana |
| `config/admanager.json` | URL e navegador do ADManager Plus |
| `config/firewalls.json` | Sistemas de gerenciamento e ADOMs |
| `config/notifications.json` | Notificações |
| `config/sharepoint.json` | Habilitação da fila, endereço do site e pasta-base na biblioteca; sem credenciais |
| `credentials/credentials.json` | Referências de acesso, sem senhas |
| `modelos/` | Modelos DOCX de Linux, ADManager e Firewalls; o AD gera seu próprio documento |

### Cofres e identidades

O cadastro solicita usuário e senha com entrada oculta:

```powershell
python -m services.access_review_v1.configure_credentials ad
```

Para usar uma janela com usuário visível, senha mascarada e botão **Colar**:

```powershell
python -m services.access_review_v1.configure_credentials ad --gui
python -m services.access_review_v1.configure_credentials zabbix --gui
```

A janela requer Tkinter e sessão gráfica. Cancelar não abre o cofre; falhas na abertura não acionam outro modo de entrada. O cadastro confirma a leitura dos valores gravados, sem testar autenticação ou iniciar coleta. Não passe senhas por argumentos, código, histórico ou arquivos temporários. O botão Colar acessa a área de transferência apenas quando acionado; limpe seu histórico depois.

Os outros identificadores são `zabbix`, `grafana`, `admanager`, `fortianalyzer` e `fortimanager`. Os segredos são protegidos por **DPAPI CurrentUser**, vinculado à identidade Windows que os cadastrou.

- **AD:** cadastro pela conta do backend e pela conta técnica, cada uma em `.credentials/access-review-ad/<SID>/secrets.json`.
- **Sistemas web:** cadastro pela conta técnica que executa o PAD, em `.credentials/access-review-web/<SID>/secrets.json`.
- **URL do Automate:** cadastro exclusivamente pela conta Windows do backend, com `python -m services.access_review_v1.configure_automate sas`.

No primeiro cadastro web para a conta Windows atual, o configurador preserva os acessos web existentes que essa mesma conta consegue ler no cofre antigo. Somente as referências de usuário e senha dos cinco sistemas web são copiadas; o cofre antigo permanece intacto. A URL do Automate, os acessos SQL e os acessos AD permanecem nos seus cofres existentes.

Se o cofre antigo existir e não puder ser lido, o cadastro é interrompido antes de criar um cofre web incompleto. Para uma identidade Windows nova, que deve cadastrar seus próprios acessos sem importar o cofre antigo, use `python -m services.access_review_v1.configure_credentials zabbix --gui --skip-legacy-import` e cadastre também os demais sistemas necessários. Depois que o cofre por conta existe, os leitores usam exclusivamente esse cofre web; referências ausentes exigem cadastro nessa conta.

A URL assinada funciona como um segredo e permanece no cofre. O navegador do Sentinel envia apenas o pedido da revisão ao backend. Copiar o cofre entre identidades Windows não transfere a capacidade de descriptografá-lo.

### Power Automate

Para cadastrar a URL em janela com campo mascarado e botão Colar:

```powershell
python -m services.access_review_v1.configure_automate sas --gui
```

O cadastro valida o formato e confirma a leitura no cofre, sem chamar o fluxo. Cancelar não grava acesso. Cole a URL integralmente, sem aspas, espaços ou Markdown. `--gui` não pode ser combinado com `test-sas`, que executa uma chamada HTTP.

O processo do backend deve receber estas configurações, sem segredos:

```text
SENTINEL_AD_EXECUTOR=power_automate
SENTINEL_AUTOMATE_AUTH=sas
SENTINEL_AUTOMATE_WINDOWS_ACCOUNT=DOMINIO\conta.tecnica
```

`SENTINEL_AD_EXECUTOR` habilita o Automate para todas as coletas completas do módulo. O desktop flow recebe `ExecutionId` e `Origem` (`Manual` ou `Mensal`) e chama `automation/Executar-PAD.ps1` com o Python do Sentinel. A origem mensal pertence ao fluxo agendado, sem ser definida pelo navegador. O iniciador retorna `0` para término normal ou cancelamento tratado, `2` para alertas e outros códigos para falhas.

## Requisitos

- Windows com PowerShell 5.1, módulos ActiveDirectory e GroupPolicy e leitura do domínio.
- Power Automate Desktop e Machine Runtime registrados, conexão da conta técnica e capacidade de RPA não assistido.
- Logon RDP autorizado e desktop disponível durante as capturas; permissões WTS para os avisos e desconexões autorizadas.
- WinRM do coletor aos servidores, com permissão de consultar contas locais e Administradores.
- Microsoft Edge, acesso aos sistemas web e modelos DOCX preenchidos.
- Leitura do código/Python e alteração nos diretórios de dados, runtime, cofres próprios e banco SQLite, incluindo os arquivos auxiliares.
- Autenticação, autorização e CSRF no Sentinel, além de ACLs NTFS para os arquivos operacionais.

A conta técnica pode aparecer nos dados auditados quando pertencer aos grupos consultados. A qualidade visual das evidências e as permissões do ambiente precisam ser conferidas no Windows de destino.

## Referências e testes

Os coletores web recebem o manifesto de referências ao cofre da instância, mesmo quando a coleta usa uma pasta isolada. A ausência do manifesto gera `INPUT_FILE_MISSING`. No Grafana, a leitura aguarda a tabela do painel visível, aceita tabelas HTML e grades acessíveis e considera apenas a opção selecionada nos campos de permissão.

Para testar os coletores web em um fluxo PAD clonado, `tools/manual/build_pad_web_package.py` gera um pacote isolado para `C:\testes`. A entrada `Executar-Homologacao.ps1 -Acao Preparar` lê modelos, configurações e apenas os quatro acessos web da identidade técnica em `C:\Automacao`, criando um cofre DPAPI próprio do pacote. O teste executa Linux e Firewalls pela entrada mensal real, com fila SQLite e resultados locais, sem seletores SQL ou publicação SharePoint. Esse roteiro não homologa a fila PostgreSQL de produção nem a integração do front.

Os coletores web registram o resultado de cada subprocesso em `instance/access_review/runtime/<execução>-collector-<área>-<tentativa>.json`. O diagnóstico identifica o Python, os diretórios utilizados, a presença dos arquivos de entrada, a etapa, a duração, o código de saída e categorias conhecidas do erro. A fila apresenta o código e o nome do diagnóstico em caso de falha; o log do executor também recebe o resumo técnico. As saídas são drenadas em paralelo com memória limitada; seu conteúdo bruto, URLs e mensagens livres não são gravados. Erros não reconhecidos permanecem como `COLLECTION_FAILED`, sem inferir a causa. Os relatórios acompanham a retenção das manuais. Não há alteração nas configurações HTTPS ou nos cofres.

- [AD V2: funcionamento e escopo](AD-V2.md).
- [Coletor AD: execução e resultados](automation/ad_v2/LEIA-ME.md).

Os testes usam dados sintéticos e cobrem execução, cofres, escopo, progresso, documentos, recuperação e retenção. Na raiz do repositório:

```powershell
python -m unittest discover -s tests/unit -p "access_review*_test.py"
git diff --check
```

## Futuras melhorias

- Classificar contas como CLT, Terceiro ou Genérico a partir de uma fonte corporativa confirmada.
