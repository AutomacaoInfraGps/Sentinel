# Revisão de Acessos

> Referência do módulo. Atualizado em 16/11/2026. Atualizar este arquivo junto
> de cada entrega funcional, operacional ou estrutural relevante.

A Revisão de Acessos automatiza a coleta de evidências de usuários, grupos e
permissões no Active Directory, Zabbix, Grafana, ADManager Plus, FortiManager e
FortiAnalyzer. Integrada ao Sentinel pela página `/revisao-acessos`,
permite executar as auditorias, acompanhar o progresso e baixar os documentos
finais de cada execução.

## Execução principal

- `web_config.py`: rotas da página, autorização, início e interrupção das revisões.
- `templates/revisao_acessos.html`: seleção de auditorias, acompanhamento, documentos e histórico.
- `runner.py`: coordenação dos coletores, montagem, validação e tratamento de falhas.
- `queue.py`: fila persistente com um consumidor e execução serializada.
- `automation/ad_v2/`: consulta do AD, capturas do PowerShell e geração de DOCX/XLSX.
- `automation/src/`: coletores web, montagem dos documentos e auxiliares de captura.

As dependências estão no `requirements.txt` da raiz. O módulo usa o ambiente
Python do Sentinel e não instala pacotes durante as coletas.

Preparação inicial, na raiz do repositório:

```powershell
.\venv\Scripts\python.exe -m services.access_review_v1.setup
```

O comando cria a estrutura local e copia configurações de exemplo somente
quando ausentes. Não substitui arquivos preenchidos. Depois de configurar os
acessos e modelos, a execução é iniciada pela página Revisão de Acessos.

## Sistemas auditados

### Active Directory

O coletor PowerShell V2 descobre o domínio, as OUs e os grupos do escopo.
Consulta grupos administrativos, membros, vínculos e delegações de suporte e
bloqueio. Captura o console real com Sistema > Sobre e a data/hora da barra de
tarefas, sem depender do ADUC para produzir essas evidências.

No painel, a área Windows oferece **Evidências do AD**, **Extração do XLSX** ou
**Ambos**. Gera `Revisao-Acessos-AD.docx` e/ou `Usuarios-AD.xlsx`, sem modelo
DOCX externo. A planilha contém usuários ativos e desativados, grupos, nome,
login, e-mail, cargo, departamento e último logon aproximado.

Em **Ambos**, a consulta mínima prepara as evidências; depois, outro PowerShell
minimizado consulta os dados completos do XLSX enquanto o principal captura.
As outras áreas podem usar a tela após as fotos do AD, antes de o XLSX terminar.
O lote aguarda a exportação antes de concluir.

A coleta usa a identidade Windows do processo, não o usuário autenticado no
navegador. Não consulta contas locais dos servidores nem calcula acesso efetivo.
Escopo, comandos e limites estão em [AD V2](AD-V2.md).

### Linux

Captura as listas de usuários e perfis de acesso do Zabbix e do Grafana.
Listas paginadas ou maiores que a área visível são percorridas para compor
as evidências. A área gera um DOCX reunindo os dois sistemas.

### ADManager Plus

Captura a configuração de conexão com o Active Directory e os acessos ao painel
administrativo. O documento reúne as evidências de configuração e delegação.

### Firewalls

Captura dispositivos gerenciados e contas administrativas do FortiManager,
contas do FortiAnalyzer e os firewalls das regionais. A configuração local
define os acessos e ADOMs utilizados na navegação.

## Tela de revisão

### Seleção e disponibilidade

As quatro áreas podem ser executadas isoladamente ou em lote. O painel permite
limpar a seleção, selecionar todas e escolher a saída do Windows. O indicador
de disponibilidade verifica configurações e modelos exigidos antes de enfileirar;
a autenticação nos sistemas é validada durante a coleta.

### Execução atual

Mostra a revisão em andamento, áreas selecionadas, barra de progresso, duração,
estimativa, etapa e eventos em tempo real. O progresso vem dos marcos publicados
pelos coletores, não de preenchimento artificial por tempo.

A interrupção cancela a execução selecionada e suas áreas restantes, sem
cancelar outros pedidos da fila. Sem revisão em andamento, o painel permanece
em estado de espera.

### Histórico e métricas

O histórico permite pesquisar por nome, data ou status, filtrar por período e
consultar o log. Os indicadores distinguem falha de coleta, falha de documento
e conclusão.

O painel **Métricas** apresenta duração, capturas concluídas e com falha,
tentativas, taxa de sucesso, regionais e média de tempo por regional.
O velocímetro usa escala fixa de 0 a 15 capturas/min. FortiManager e suas
regionais aparecem juntos, sem duplicar os totais.

O comparativo usa a última coleta anterior de sucesso com o mesmo escopo e
opção Windows. Dados antigos não registrados aparecem como “—”; remontagens
não contam como novas capturas. As animações respeitam a redução de movimento.

## Documentos e evidências

Os DOCX seguem uma abertura padronizada com logo, responsável, sistema,
ambiente, coletor, horários e classificação Restrita. O rodapé usa o responsável
e o horário da coleta; remontar não troca esses dados pelos de quem gera o arquivo.

As evidências são organizadas por sistema ou regional. Listas já presentes
nos prints não são transcritas em textos redundantes. Referências internas
são usadas quando há reaproveitamento de evidências, sem exigir hyperlinks
onde não são necessários.

O painel disponibiliza os documentos finais aprovados por execução. O usuário
seleciona as áreas e baixa um ZIP, sem modelos, configurações, logs ou credenciais.
Copiar um documento de uma nova revisão não substitui os downloads anteriores.

Quando a coleta terminou e a montagem falhou, **Gerar documentos novamente**
reutiliza os insumos preservados, confere os hashes e trabalha em uma pasta
isolada, sem consultar os sistemas outra vez. Arquivos incompletos ou alterados
impedem a recuperação. SHA-256 verifica integridade; não é assinatura digital.

## Fila e tratamento de falhas

A fila é FIFO, persistida em SQLite, com limite de 100 pedidos aguardando.
Capturas que usam o desktop são executadas sequencialmente. Tentativas,
intervalo e timeout são configuráveis; falha em uma área não impede as seguintes.

Linux, ADManager e Firewalls preservam a coleta validada antes do logout.
Falha ou travamento posterior no fechamento gera aviso separado e não repete
capturas concluídas. A finalização web tem limite de 20 segundos e encerra
somente os processos pertencentes ao coletor, não navegadores externos via CDP.

No AD V2, fechar janelas também é uma etapa separada. Falhas de coleta
permanecem no resultado; dados parciais não são convertidos em sucesso.
O resultado final ainda depende da montagem e da validação dos documentos.

Os PNGs só são removidos após validação do lote, quando a limpeza está habilitada.
Falha ou interrupção preserva as evidências. Se o Sentinel parar durante uma
revisão, ela é marcada como interrompida, sem nova coleta automática.

## Configuração e credenciais

Os arquivos preenchidos ficam em `instance/access_review/`:

| Local | Conteúdo |
| --- | --- |
| `config/auditorias.json` | Áreas, tentativas, timeout, retenção e limpeza |
| `config/linux.json` | URLs e navegador do Zabbix/Grafana |
| `config/admanager.json` | URL e navegador do ADManager Plus |
| `config/firewalls.json` | Acessos e ADOMs do FortiManager/FortiAnalyzer |
| `config/notifications.json` | Exibição das notificações no sino |
| `credentials/credentials.json` | Referências ao cofre, sem senhas |
| `modelos/` | Modelos DOCX de Linux, ADManager e Firewalls |

Para cadastrar um acesso, use a mesma conta Windows que executa o Sentinel:

```powershell
.\venv\Scripts\python.exe -m services.access_review_v1.configure_credentials zabbix
```

Os outros identificadores são `grafana`, `admanager`, `fortianalyzer` e
`fortimanager`. Usuário e senha são solicitados com entrada oculta e protegidos
pelo cofre DPAPI `CurrentUser`. Não devem ser passados como argumentos.
O legado `credentials.env` não é lido nem migrado automaticamente.

## Requisitos e segurança

- Windows com sessão gráfica disponível e desbloqueada para a coleta visual.
  O módulo não cria nem desbloqueia essa sessão.
- PowerShell 5.1 e RSAT/ActiveDirectory para AD V2; Microsoft Edge para os coletores web.
- Conta com leitura dos sistemas auditados e gravação nas pastas de resultados.
- Modelos de Linux, ADManager e Firewalls na pasta configurada; AD V2 monta seu próprio DOCX.
- Autenticação de operador e CSRF nas operações da página. Credenciais e saída
  bruta dos coletores não são devolvidas ao navegador.
- ACLs NTFS restritas para cofre, scripts, configurações, modelos e resultados.
  O `.gitignore` reduz o risco de versionamento acidental, mas não controla acesso local.
- HTTPS com cadeia corporativa confiável. O exemplo do ADManager permite HTTP;
  essa exceção não criptografa o login e exige aceite do responsável pelo ambiente.

Capturas incluem o desktop: a sessão deve ser dedicada, sem informações alheias
à auditoria. A validação estrutural dos documentos não substitui a conferência visual.

## Estrutura

```text
services/access_review_v1/
|-- runner.py                 # Coordenação da execução
|-- queue.py                  # Fila persistente
|-- process_guard.py          # Controle dos processos do coletor
|-- ad_v2.py                  # Integração do AD V2
|-- documents.py              # Aprovação e download dos documentos
|-- recovery.py               # Preservação e remontagem
|-- metrics.py                # Métricas da captura
|-- persistence.py            # Histórico local
|-- notifications.py          # Eventos para o sino
|-- settings.py               # Configuração e caminhos
|-- configure_credentials.py  # Cadastro no cofre
|-- config/                   # Exemplos sem credenciais reais
|-- automation/ad_v2/         # Coletor PowerShell e geradores do AD
`-- automation/src/           # Coletores web e montagem dos DOCX
```

Evidências, documentos e diagnósticos ficam fora do código, em `instance/access_review/`.
A fila usa `queue.sqlite3`; o histórico do sino usa `executions.sqlite3`.
Os documentos aprovados ficam em `dados/documentos/<execucao>/<area>/`.

## Validação

Na raiz do repositório:

```powershell
.\venv\Scripts\python.exe -m unittest tests.unit.access_review_runner_test tests.unit.access_review_notifications_test tests.unit.access_review_api_test tests.unit.access_review_security_test
git diff --check
```

Os testes usam dados sintéticos. Coleta real, qualidade das imagens e permissões
do ambiente precisam de homologação separada.

## Documentação

- [AD V2: funcionamento e escopo](AD-V2.md).
- [Guia do coletor: execução, resultados e testes](automation/ad_v2/LEIA-ME.md).
- [Revisão de segurança](SECURITY_REVIEW.md).
- [Descoberta AD legada](DESCOBERTA-AD.md), para os fluxos V1.
- O protótipo `Coletar-AD-SemInterface.ps1` e seu gerador
  `Gerar-RevisaoAD-SemInterface.py`, em `automation/ad_v2/`, produzem DOCX/XLSX
  de consultas estruturadas; não substituem a coleta visual do painel.

## Futuras melhorias

- Integrar Power Automate não assistido para gerenciar a sessão de captura,
  preservando a fila e os resultados no Sentinel.
- Agendar a coleta mensal para o dia 5, às 06h, no fuso de Brasília.
- Homologar conta exclusiva, permissões de RDP e credenciais na execução não assistida.
- Avaliar atividade do mouse durante as capturas, com aprovação de AD/Segurança
  e teste de eficácia contra o bloqueio por inatividade.

Esses itens ainda não estão implantados e dependem de aprovação e homologação.
