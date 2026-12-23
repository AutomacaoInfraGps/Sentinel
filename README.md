# Sentinel - Automacao e Monitoramento de Infraestrutura

> Referencia viva do projeto. Atualizado em 03/12/2026. Toda alteracao
> funcional, operacional ou estrutural deve atualizar este arquivo no mesmo
> commit.

O Sentinel e uma aplicacao web Flask para automacao, consulta e monitoramento
da infraestrutura do Grupo GPS. Ele consolida regionais, servidores, VMs,
links, VPNs, switches, firewalls, licencas, APs UniFi, certificados, relatorios
e rotinas operacionais.

## SofIA

A arquitetura atual combina interpretação local no Ollama, orquestração no n8n e consultas autorizadas no Sentinel. O guia do módulo descreve os arquivos ativos, a implementação histórica e o processo de atualização. [Guia da SofIA](sofia/README.md)

## Fluxo neural de redes

O mapa usa pictogramas SVG por categoria para identificar links, firewalls, switches, servidores, VPNs, APs UniFi e redes Wi-Fi. A legenda lateral usa as mesmas imagens. Os arquivos ficam em `static/fluxo_neural_de_redes/device-*.svg` e são carregados pelo template `templates/fluxo_neural_redes.html` para o canvas e a legenda.

## Execucao principal

- `run_web_service.py`: inicia o Flask com Waitress na porta 5000.
- `web_config.py`: aplicacao web, rotas, cache e regras de negocio.
- `gerenciador_atualizacoes.py`: atualizacoes operacionais em background.
- `executar_tudo.py`: checklist e dashboard consolidado offline.
- `environment.json`: configuracao local e credenciais; nunca versionar.
- `estrutura_regionais.json`: cadastro local das regionais; nunca versionar.

Instalacao e inicializacao:

```powershell
pip install -r requirements.txt
.\restart_web_service.ps1
```

Alternativamente:

```powershell
python run_web_service.py
python executar_tudo.py --no-browser
```

A aplicacao fica disponivel em `http://localhost:5000`.

As dependencias Python ficam centralizadas no `requirements.txt`, inclusive
para a Revisao de Acessos e o catalogo FortiOS.
Para verificar a importacao real do servidor, em processo isolado e com dados
temporarios, execute `python -B -m unittest tests.unit.web_config_import_test -v`.

## Atualizacao e cache

O checklist executa o lote completo e gera a primeira fotografia/cache do dia.
O mapa funciona como atualizador operacional continuo:

- Com o mapa aberto, a atualizacao automatica e solicitada a cada **1 minuto**.
  A trava do backend impede a execucao simultanea de duas coletas.
- Links, VPNs, switches, firewalls, servidores e APs sao consultados.
- Somente registros alterados devem ser persistidos e registrados no historico.
- Infraestrutura, Regionais, Checklist e Mapa consomem a mesma base operacional,
  evitando estados diferentes entre as telas.
- O endpoint do mapa possui TTL configuravel por
  `MAPA_MONITORAMENTO_TTL_SECONDS`, com padrao de **300 segundos**.
- Enquanto uma coleta estiver em andamento, o mapa consulta o cache a cada
  **15 segundos**. Falhas transitórias preservam a ultima visualizacao valida e
  geram nova tentativa automatica, inclusive ao retornar para a aba ou quando a
  conexao de rede voltar.
- Caches especificos de integracoes continuam existindo para limitar chamadas
  externas; atualizacoes manuais podem forcar uma nova consulta.

## Modulos monitorados

### Manutencao do Active Directory (backend)

As rotinas de inatividade, validacao de Pager, pendencias em Regionais/Computadores
e exclusao por hostname ficam em [services/ad_maintenance](services/ad_maintenance/README.md).
As pendencias regionais e os nomes Microsoft sao tratados numa consulta unificada
das 12h30, com exclusao por nome somente apos mais de seis horas de criacao no AD.
Executam de forma independente do frontend, com simulacao por padrao, diario
privado, limites de alteracoes e fila Graph para alertas e resumo mensal.
Na V1, todos os alertas e relatorios seguem somente para Infra, sem baseline
ou encaminhamento para grupos regionais. A baseline e as decisoes regionais
ficam reservadas em `services/ad_maintenance/v2`. Nenhuma tarefa ou alteracao
AD e ativada pela aplicacao.

### Regionais

A pagina principal consolida todos os componentes por regional. A tela de
detalhes apresenta servidores, links, switches, firewalls e acoes preventivas.

### Mapa

O mapa do Brasil mostra o estado operacional por regional, alertas e historico.
Os estados visuais sao normal, atencao, critico e manutencao. O valor tecnico
interno `warning` deve ser apresentado ao usuario como **atencao**.

O mapa embutido no checklist mantem seu visual proprio, mas recebe o mesmo
payload consolidado, estados e regras de dispositivos do mapa principal. Para
validar exatamente esse componente pelo cache sem gerar o checklist completo,
acesse `/mapa/checklist-preview`.

Tambem e possivel gerar um HTML estatico usando somente o ultimo cache:

```powershell
python tools/manual/gerar_preview_mapa_checklist.py
```

O resultado fica em `output/mapa_checklist_preview.html`.

O checklist final incorpora HTML, CSS, JavaScript e dados do mapa no proprio
arquivo. Ele pode ser aberto em outra maquina sem Flask, API ou arquivos da
pasta `output`. A fonte visual versionada fica em
`templates/mapa_checklist_base.html`; previews em `output/` sao descartaveis.
O CSS extraido do mapa e balanceado antes da incorporacao para nao interferir
nos cards da visao por dispositivo.

Na lateral do mapa do checklist, os contadores exibem somente total de
regionais e problemas operacionais: servidores, links, switches, APs e VPNs
offline, alem de firewalls offline e licencas de firewall a vencer. Cada
contador filtra as regionais correspondentes. Ao selecionar uma regional, a
lateral continua mostrando somente esses sete contadores de problema, sem
contadores online ou de admins. Os tooltips mostram no maximo dois problemas e
usam `...` quando existem alertas adicionais.

### Servidores e VMs

Monitora disponibilidade, servicos, seguranca e dados de VMs. Servidores em
manutencao no Zabbix nao devem ser tratados como offline.
O cadastro regional permite editar e excluir servidores diretamente no JSON;
a exclusao recarrega a estrutura antes de persistir para evitar dados defasados.
Na tela de detalhes, o JSON define o inventario de servidores e o cache fornece
somente status e horarios, sem recriar cards de servidores ja excluidos.
Timeouts da coleta WMI sao identificados como consulta indisponivel, sem serem
confundidos automaticamente com indisponibilidade do servidor.

### Switches

Usa a API do Zabbix e rotinas de backup. Diferencia online, offline, atencao,
manutencao e inativo. A manutencao e conciliada com as GMUDs ativas.
Quando um switch pertence a mais de um host group regional no Zabbix, grupos
explicitos no formato `REGIONAL ...` prevalecem sobre grupos tecnicos `REG_...`.
A atualização manual de switches republica imediatamente a leitura do Zabbix
no estado operacional compartilhado por Infraestrutura, Regionais e Mapa.
Na tela de switches, `Recarregar inventário do Zabbix` sincroniza hosts, IPs e
host groups; `Verificar Todos` também consulta e atualiza os estados operacionais.
Regionais com nomes parcialmente coincidentes permanecem separadas: por exemplo,
`REG_MACAE` e `REG_GRSA_MACAE` são entidades distintas, embora ambas usem UF `RJ`.
O código exato da regional prevalece sobre nomes e descrições compartilhados.
O host group original também é preservado em `regional_zabbix`, permitindo que
a aba de Infraestrutura refaça o agrupamento sem depender de snapshots anteriores.
A listagem de Infraestrutura prioriza `output/switches_status_cache.json`,
persistido pela última consulta ao Zabbix, e usa o inventário em memória apenas
como fallback. Assim, uma instância iniciada antes da recarga não conserva o
agrupamento regional antigo na interface.

### Firewalls e licencas

O firmware do FortiManager e normalizado por componentes: `os_ver=7.0`,
`mr=4`, `patch=13` resulta em `7.4.13`. Versoes completas prevalecem sobre
componentes redundantes; versoes de quatro componentes nao sao avaliadas.
Procedimento de renovacao dos dados: [correcao de firmware](docs/FIREWALL_FIRMWARE_NORMALIZACAO.md).

Usa FortiManager e FortiGate para disponibilidade, modelo, serial, firmware e
licencas FortiCare. Disponibilidade e licenca possuem filtros independentes.
Quando uma consulta de licenca fica indisponivel, a ultima data valida pode ser
preservada sem transformar o equipamento automaticamente em offline.

### Links e VPNs

As interfaces WAN são consultadas pelo FortiManager. Para VPNs, configure
`fortimanager.vpn_hub_device` com o nome exato do FortiGate hub no inventário do
FortiManager. O Sentinel lê os túneis configurados e seus comentários no banco
do FortiManager e consulta os túneis ativos pelo proxy somente leitura
`/sys/proxy/json`, usando o monitor `/api/v2/monitor/vpn/ipsec`.

O perfil associado à API key precisa ter acesso de leitura ao ADOM, à
configuração `vpn/ipsec/phase1-interface` do hub e ao proxy de monitoramento do
dispositivo. Enquanto essa permissão não estiver disponível, a atualização usa
temporariamente a conexão direta legada com o FortiGate e informa essa origem
na mensagem exibida após a atualização. As credenciais diretas só devem ser
removidas depois que a mensagem confirmar `Fonte: FortiManager`.

Os dados coletados são associados e persistidos na regional correspondente.
Se a listagem de devices do FortiManager ficar temporariamente indisponivel, o
ultimo cache de firewalls e usado somente para resolver nome e IP do FortiGate;
a situacao atual das interfaces continua sendo consultada no FortiManager.
O campo `estado`/`uf` das regionais e salvo em `estrutura_regionais.json` e tem
prioridade sobre o mapeamento legado de estados ao posicionar a regional no mapa.
Quando ainda não existe UF salva, a tela de edição sugere automaticamente o
valor desse mapeamento legado, que pode ser alterado e persistido pelo usuário.

### APs UniFi

Coleta diretamente da controladora UniFi por `Unifi.Py`, incluindo modelo real,
firmware, clientes e metricas de radio. O IP e usado para conciliar manutencao
com o Zabbix e impedir falso offline. No checklist, APs conciliados como em
manutencao sao excluidos dos contadores, alertas e detalhes operacionais.

Os codigos de hardware retornados pela controladora sao convertidos para nomes
de exibicao em `services/unifi_models.py`; codigos desconhecidos sao mantidos.
A normalizacao tambem ocorre na leitura do cache operacional, permitindo que
registros anteriores sejam corrigidos sem aguardar a proxima rodada do mapa.

### Contatos e relatórios

O cadastro de e-mails usa uma planilha XLSX com `NOME_REGIONAL` para o padrão
SLA/Sentinel e `NOME_REG_FORTI` para a correspondência exata do relatório no
FortiAnalyzer. A API de mapeamento resolve qualquer uma das chaves e retorna os
destinatários, seus papéis e primeiros nomes. O editor altera contatos de
regionais existentes; novas linhas são incluídas pelo fluxo `Cadastrar regional`,
que também impede nomes SLA ou correspondências FortiAnalyzer duplicadas.
No Windows, o XLSX deve estar fechado no Excel e a conta do serviço web precisa
ter permissão de gravação na pasta configurada.

### Certificados, AD e relatorios

Inclui validade de certificados, replicacao do Active Directory, preventivas,
capturas de portais internos, dashboard consolidado e envio por Microsoft
Graph.

### AlertAD - Monitoramento de contas

O AlertAD acompanha autenticacoes, bloqueios e validade de senhas na aba Active
Directory do Monitor de Admins. A V2 separa coleta recente de recuperacao
historica, com persistencia em lotes, efeitos idempotentes e publicacao para a
tela e o sino. Avisos de senha expirada comecam a partir do setimo dia.

O worker aplica retencao do conteudo bruto processado apos 48 horas e dos
detalhes de autenticacao apos sete dias, preservando alertas, bloqueios,
deduplicacao e totais dos graficos. O SQLite reutiliza o espaco liberado;
a limpeza nao reduz automaticamente o tamanho fisico dos arquivos.

Funcionamento, regras, requisitos e estrutura estao no
[README do AlertAD V2](services/alertad_v2/README.md).

### SofIA

Assistente orquestrada pelo n8n em `sofia/`, protegida por Flask-Login, limite de
requisicoes e auditoria. As perguntas seguem para o Ollama local com dados e
escopo de acesso controlados pelo Sentinel.

## Integracoes

- Zabbix API
- UniFi Controller
- FortiManager, FortiGate e FortiAnalyzer
- Active Directory e WinRM
- Microsoft Graph
- GPS Amigo, Saturno, AppGate e portais internos

As credenciais ficam em `environment.json`. Use `environment.example.json` como
referencia segura de configuracao.

## Estrutura

```text
Automacao/
|-- run_web_service.py
|-- web_config.py
|-- security_hardening.py  # sessao, CSRF e seguranca HTTP
|-- regional_access.py     # permissoes e escopo regional pelo AD
|-- gerenciador_atualizacoes.py
|-- executar_tudo.py
|-- services/              # servicos de dominio ativos
|-- clients/               # clientes de integracao
|-- auth/                  # autenticacao e autorizacao
|-- sofia/                 # assistente virtual
|-- templates/             # templates Jinja2
|-- static/                # CSS, JavaScript e imagens
|-- tests/unit/            # testes automatizados
|-- tests/manual/          # verificacoes sob demanda
|-- tools/manual/          # diagnosticos manuais
|-- tools/maintenance/     # manutencao do repositorio
|-- docs/                  # documentacao atual
|   `-- archive/           # material historico
|-- data/                  # dados locais de execucao
|-- output/                # dashboards, caches e relatorios
`-- logs/                  # logs da aplicacao
```

A lista de arquivos que ainda precisam permanecer na raiz e as areas legadas
estao em [docs/ESTRUTURA_PROJETO.md](docs/ESTRUTURA_PROJETO.md).

## Documentacao

- [Indice da documentacao](docs/README.md)
- [Revisão de Acessos](services/access_review_v1/README.md)
- [Estrutura atual](docs/ESTRUTURA_PROJETO.md)
- [Guia de configuracao](GUIA_CONFIGURACAO.md)
- [Autenticacao](README_AUTH.md)
- [Seguranca](GUIA_SEGURANCA.md)
- [Implantacao segura](docs/SECURITY_DEPLOYMENT.md)
- [Fluxo do desenvolvedor JR](GUIA_JR_HOMOLOGACAO.md)
- [Producao e homologacao](GUIA_AMBIENTES_PROD_HML.md)
- [Changelog](CHANGELOG.md)
- [AlertAD V2](services/alertad_v2/README.md)

## Seguranca e arquivos locais

Nunca versione `environment.json`, `estrutura_regionais.json`,
`admin_baseline.json`, credenciais, caches, HTML gerado ou ambientes virtuais.
Revise `git status` antes de cada commit.

Arquivos como `diagnostico.json`, `resultados_verificacao.json`,
`status_servidores.html` e `.venv/` sao locais e estao no `.gitignore`.

### Componentes carregados automaticamente

Os arquivos abaixo fazem parte da aplicacao e nao devem ser executados
separadamente:

- `security_hardening.py`: exige autenticacao por padrao, valida CSRF, protege
  sessao e cookies e adiciona cabecalhos HTTP de seguranca.
- `regional_access.py`: converte os grupos do Active Directory em visao
  corporativa, visao completa, operacao administrativa ou escopo regional.
- `static/security.js`: envia o token CSRF nos formularios, `fetch` e chamadas
  AJAX da interface.
- `auth_ad.py`: autentica no AD pelo modulo ActiveDirectory do PowerShell, sem
  colocar a senha na linha de comando.

O `web_config.py` importa e inicializa esses componentes ao subir o Sentinel.
Os arquivos antigos `web_config_hierarquico.py` e os equivalentes em `web/`
sao somente pontos de compatibilidade e encaminham para a aplicacao principal.

### Matriz resumida de acesso

- `GGS_SUPORTE_*`: acesso somente as regionais associadas ao grupo.
- `Remote Desktop Users` e `Account Operators`: visao completa, sem operacoes
  administrativas.
- OU `Usuarios Administrativos`: visao completa e operacoes do Sentinel.
- `GGS_SUPORTE_CORPORATIVO` e administradores do dominio: visao e operacao
  completas; administradores autorizados tambem gerenciam associacoes.

A tela `Permissoes Regionais` apresenta a base inicial e os vinculos adicionais.
Correcoes, desativacoes e restauracoes sao persistidas em
`output/regional_access_mappings.json`; inclua esse arquivo na rotina de backup
do ambiente de producao. A trilha das ultimas alteracoes, com usuario, data,
acao e IP de origem, fica em `output/regional_access_audit.json`; esse arquivo
tambem deve fazer parte do backup para preservar o historico administrativo.

Alteracoes de grupos do AD passam a valer em um novo login. Por padrao, a
sessao permanece ativa ate o logout ou fechamento do navegador, inclusive
quando o servico web e reiniciado. A identidade minima necessaria para restaurar
a sessao fica no cookie assinado, sem senha ou credencial do AD. Para reativar
um prazo, defina `SENTINEL_SESSION_TIMEOUT_MINUTES` com um valor maior que zero.

### HTTPS e producao

O codigo esta preparado para cookies seguros e HSTS, mas a protecao da senha
na rede depende da publicacao por HTTPS. Enquanto o acesso ocorrer por
`http://<ip>:5000`, a comunicacao entre navegador e servidor nao estara
criptografada.

Em producao, configure no servico:

```text
SECRET_KEY=<chave aleatoria com pelo menos 64 caracteres>
SENTINEL_HTTPS_ENABLED=true
SENTINEL_TRUST_PROXY=true
SENTINEL_TRUSTED_HOSTS=<fqdn-interno>,<ip-do-proxy>
SENTINEL_SESSION_TIMEOUT_MINUTES=0
AUTOMACAO_WEB_HOST=127.0.0.1
AUTOMACAO_WEB_PORT=5000
```

O proxy reverso deve publicar o HTTPS e redirecionar HTTP para HTTPS. Consulte
[docs/SECURITY_DEPLOYMENT.md](docs/SECURITY_DEPLOYMENT.md) antes de publicar.
`SENTINEL_TRUST_PROXY=true` confia em exatamente um proxy para o IP de origem e
o protocolo. Use essa opcao somente com `AUTOMACAO_WEB_HOST=127.0.0.1`, de modo
que clientes da rede nao alcancem o Waitress diretamente. O inicializador
configura o proprio Waitress para aceitar `X-Forwarded-For` e
`X-Forwarded-Proto` somente do IIS local e recusa iniciar se o modo de proxy for
combinado com um listener exposto na rede.

### Canal interno da SofIA com o n8n

O n8n usa uma identidade tecnica exclusiva para acessar a API interna da SofIA.
Esse canal nao reutiliza cookie do navegador, senha do Active Directory ou
credencial pessoal. O contrato comeca fechado para saude, descoberta de
capacidades e leitura minima de alertas:

```text
GET /api/internal/sofia/v1/health
GET /api/internal/sofia/v1/capabilities
GET /api/internal/sofia/v1/alerts
```

`alerts.read` fornece somente o resumo, a validade do snapshot e ate 100
alertas ativos com identificacao operacional minima. O endpoint nao entrega
inventario completo, credenciais, segredos ou dados de sessao e nao executa
acoes no Sentinel.

Configure estas variaveis no processo do Sentinel, nunca no Git ou no
`environment.json`:

```text
SENTINEL_N8N_KEY_ID=<identificador-da-chave>
SENTINEL_N8N_HMAC_SECRET=<segredo aleatorio exclusivo com pelo menos 32 caracteres>
SENTINEL_N8N_ALLOWED_NETWORKS=<ip-ou-rede-do-n8n-em-CIDR>
SENTINEL_N8N_MAX_CLOCK_SKEW_SECONDS=60
```

O Sentinel assina e valida metodo, caminho, timestamp, nonce e hash do corpo com
HMAC-SHA256. Nonces aceitos sao persistidos em `instance/` para bloquear replay.
O segredo correspondente deve ficar em uma credencial Crypto criptografada no
n8n, nunca em um campo comum do workflow.

O canal de producao usa
`https://<fqdn-interno>/api/internal/sofia/v1/health`, publicado pelo proxy
reverso. A porta do Waitress permanece restrita ao loopback e nao deve ser
exposta na rede.

Quando uma CA interna for utilizada, o certificado publico em PEM deve ser
instalado no host Linux e montado no container do n8n. O servico `n8n` do
Compose deve manter estas configuracoes, usando o nome definido no ambiente:

```yaml
environment:
  NODE_EXTRA_CA_CERTS: /etc/ssl/certs/empresa-ca.crt
volumes:
  - /usr/local/share/ca-certificates/empresa-ca.crt:/etc/ssl/certs/empresa-ca.crt:ro
```

Nao desative a verificacao TLS para contornar erros de certificado. Consulte
[`sofia/docs/AUTENTICACAO_SERVICO_N8N.md`](sofia/docs/AUTENTICACAO_SERVICO_N8N.md).

### Testes automatizados de seguranca

Os arquivos em `tests/unit/` nao sao servicos e nao ficam executando em
background. Eles devem ser executados durante o desenvolvimento, antes do push
ou durante a homologacao.

Para executar somente os testes de autenticacao, permissoes e HTTP:

```powershell
python -m unittest tests.unit.auth_ad_access_test tests.unit.regional_access_test tests.unit.security_http_test tests.unit.sofia_service_auth_test
```

Para executar toda a suite automatizada:

```powershell
python -m unittest discover -s tests -p "*_test.py"
```

Esses testes utilizam simulacoes de usuario e nao precisam da senha real do AD.
Eles verificam, entre outros pontos, acesso anonimo, CSRF, redirecionamento,
separacao entre visualizacao e operacao e bloqueio entre regionais.
O teste `sofia_service_auth_test` tambem cobre assinatura invalida, expiracao,
replay, origem de rede nao autorizada e ausencia de segredo.

### Auditoria de dependencias

`pip check` verifica somente se as versoes instaladas sao compativeis entre si:

```powershell
python -m pip check
```

`pip-audit` consulta uma base externa de vulnerabilidades conhecidas. Essa
verificacao e manual e nao deve ser colocada na inicializacao do Sentinel:

```powershell
python -m pip install pip-audit
python -m pip_audit -r requirements.txt
```

Se o proxy corporativo interceptar HTTPS, configure o certificado raiz
corporativo no Python antes da instalacao. Nao use `--trusted-host` e nao
desative a validacao TLS apenas para contornar o erro de certificado.

## Validacao antes do push

```powershell
python -m unittest discover -s tests/unit -p "*_test.py"
python -m py_compile run_web_service.py web_config.py gerenciador_atualizacoes.py executar_tudo.py
git diff --check
git status
```

O Waitress nao possui auto-reload. Reinicie o servico depois de alteracoes no
backend.

Na atualizacao dos links, o Sentinel resolve o firewall pelo cadastro/cache da
regional e consulta o monitor de interfaces do FortiManager. Para cada link, o
status usa o `packet loss` do SLA `MONITOR_ZABBIX`: abaixo de 100% e online e
100% de perda e offline. Sem esse dado, `Link Mode` e o SLA agregado sao usados como
contingencia. Os valores permanecem armazenados separadamente para diagnostico.
Se a credencial da API nao tiver permissao para consultar esses endpoints, a
atualizacao preserva o ultimo estado valido em vez de registrar uma queda falsa.
O checklist sincroniza os links pela mesma rotina central e depois consome
`links_internet_auto`; ele nao recalcula separadamente os links de SP/RJ.

O mapa do checklist reutiliza a criticidade do mapa principal nas cores e no
posicionamento dos tooltips. Seus filtros e contadores continuam independentes.
Ao abrir uma regional, os equipamentos permanecem separados em cards
individuais dentro dos grupos de servidores, APs, switches, links, VPNs e
firewalls.
Os cards e os contadores da expansao sao hidratados pelo mesmo cache operacional
do mapa, evitando divergencia de status entre o alerta e o dispositivo.
Ao clicar em uma regional, ponto ou tooltip, o checklist isola a regional
selecionada na lista e no mapa ate o usuario voltar para a visao anterior.

## Manutencao da documentacao

O chat da SofIA usa um avatar frontal no cabecalho e outro lateral no acionador
flutuante ampliado do canto inferior direito, independentes do logo principal. Quando
fechado, o acionador preto exibe um balao de apresentacao clicavel.
O destaque principal da pagina de Regionais usa o logo horizontal dedicado
`static/branding/sentinel_regionais_logo.png`.
O simbolo isolado usado nos formularios de Regionais e na navegacao permanece
centralizado em `static/branding/sentinel_x_men_head.png`.
As novas mensagens da SofIA, incluindo a saudacao inicial e respostas prontas,
sao exibidas com animacao de digitacao; o historico ja lido abre imediatamente.
Enquanto o usuario ainda nao enviou uma mensagem, a saudacao reinicia a
animacao de digitacao em toda nova abertura do chat.
No chat, as mensagens da SofIA usam azul claro com destaque luminoso e as do
usuario usam o azul institucional escuro.

O Monitor de Admins valida as respostas do FortiManager antes de comparar com
a baseline. Falhas e respostas incompletas aparecem como consulta indisponivel,
preservando a ultima lista valida sem gerar divergencias. Remocoes precisam ser
observadas em duas coletas validas consecutivas antes de gerar alerta.

O checklist omite contadores e segmentos de grafico de dispositivos inativos.
Esses registros permanecem nos caches operacionais, mas nao sao somados como
offline ou atencao no mapa lateral.
O mesmo vale para firewalls e licencas cuja consulta esteja indisponivel: eles
continuam registrados no cache para diagnostico, mas nao entram nos totais,
cards ou tabelas do checklist. Um firewall realmente offline continua sendo
exibido normalmente como incidente operacional.

### Central de notificacoes

As paginas autenticadas exibem um sino fixo acima da SofIA. A central usa o
snapshot `output/sentinel_operational_state.json`, sem realizar consultas
externas durante a navegacao, e concentra quedas de links, VPNs, APs, switches,
firewalls e servidores, licencas de firewall em atencao e divergencias do
Monitor de Admins. VPNs sem correspondencia exata com uma regional tambem geram
alerta. Equipamentos em manutencao nao entram na lista.

O contador representa ocorrencias ainda nao vistas pelo usuario autenticado.
Ao abrir o painel, o lote atual e marcado como visto e o contador desaparece,
mas os alertas permanecem disponiveis ate serem resolvidos. O estado de leitura
por login fica em `output/notification_user_state.json`.
Enquanto houver ocorrencias nao vistas, a mesma quantidade aparece no titulo da
aba do navegador, por exemplo `(3) VPN IPsec`. O prefixo some junto com o badge
quando o usuario abre o painel.
O sino fica no canto superior direito, separado da SofIA. A lixeira do painel
dispensa as ocorrencias atuais apenas para o usuario logado; uma nova mudanca de
estado do mesmo equipamento gera outra notificacao normalmente. Alertas de VPN
sem vinculo sao persistentes e permanecem visiveis, ja como lidos, ate que uma
regional compativel seja encontrada.
Cada item abre a tela operacional correspondente com a busca ja preenchida.
Alertas de servidor abrem diretamente os detalhes da regional, posicionam a
tela na secao de servidores e destacam o equipamento para teste ou edicao.
O sino consulta o estado operacional a cada 30 segundos. Quando o cache do mapa
ultrapassa seu TTL, essa consulta inicia uma nova coleta e passa a acompanhar a
atualizacao a cada 10 segundos. Durante falhas ou coletas demoradas, os ultimos
alertas conhecidos permanecem visiveis com indicacao de atualizacao, em vez de
o painel ficar vazio. Nos detalhes da regional, o snapshot tambem so substitui
o status salvo quando sua verificacao for igual ou mais recente.
Essa validacao de idade tambem protege as telas de servidores, switches, links,
VPNs e firewalls: o parametro `q` da notificacao atua somente na busca visual e
nunca altera ou restaura o status contido no alerta.

Na pagina de VPNs, o botao Atualizar VPN recarrega o cadastro de regionais,
consulta o FortiGate e refaz todos os vinculos antes de publicar o novo resultado
no grupo `vpns` do estado operacional. Assim, tuneis que estavam em
`SEM_REGIONAL` sao associados quando uma regional compativel for criada. A pagina
ignora snapshots de VPN com mais de seis horas e realiza nova consulta.
Na mesma sessao SSH, a coleta consulta `show vpn ipsec phase1-interface` e usa o
campo `comments` como primeira fonte do vinculo regional. O nome tecnico do tunel
continua sendo usado como fallback quando o comentario estiver vazio ou nao
corresponder com seguranca a uma regional cadastrada. O registro operacional
informa a origem em `vinculo_regional_origem` (`comentario`, `tunel` ou
`sem_vinculo`).
O pareamento aceita abreviacoes e pequenas variacoes apenas quando existe uma
unica regional claramente compativel; nomes curtos ou ambiguos continuam sem
vinculo para evitar associacoes incorretas.
Limpar filtro remove simultaneamente o filtro de status, a busca e o parametro
`q` recebido por links de notificacao.

O mesmo comportamento e compartilhado pelos botoes Limpar filtro de Regionais,
Antenas UniFi, Switches e Cadastro de E-mails: o filtro dos contadores, o texto
de busca e o parametro `q` sao removidos juntos.

O botao Atualizar Links da aba de Infraestrutura executa a sincronizacao central
em segundo plano e atualiza a tela com o mesmo `links_internet_auto` consumido
pelo checklist. Links canonicos sem IP tambem permanecem na consolidacao.
Os dois botoes globais de Atualizar Links (Regionais e Infraestrutura) consultam
todas as regionais; o botao em Detalhes consulta apenas sua regional; e Testar
consulta apenas o link selecionado. Todos convergem em `_coletar_links_regional`.
O status prioriza o packet loss do SLA `MONITOR_ZABBIX`: abaixo de 100% online e
100% de perda offline. Sem uma leitura valida, o ultimo estado e preservado em vez de
transformar ausencia de resposta em queda.
Quando o FortiGate omite o percentual porque o `MONITOR_ZABBIX` esta totalmente
`down`, o Sentinel interpreta esse retorno como 100% de perda e mantem a mesma
prioridade sobre o fallback de Link Mode.
Uma consulta concluida com sucesso sempre renova `ultima_verificacao`, mesmo
quando o status permanece igual. O historico continua registrando somente
mudancas reais de conteudo ou status.
Nos detalhes da regional, `links_internet_auto` e a fonte autoritativa depois
da primeira sincronizacao. O snapshot operacional antigo nao pode restaurar um
link que ja deixou de existir no FortiManager.
Falhas de consulta ao FortiManager preservam o ultimo cache, mas sao exibidas
com estado visual de erro (icone `X` vermelho), nunca como sucesso.
O device da regional e resolvido pelo inventario atual do FortiManager mesmo
quando os links ainda guardam um IP antigo, sem depender de um cache auxiliar
ou de uma excecao por regional.
Quando o FortiManager retorna membros monitorados no SD-WAN, somente essas
interfaces compoem os links operacionais. Nomes legados como `dmz` e `ha1` sao
aceitos quando possuem IP publico, papel WAN e provedor identificado.
O teste de um unico link reutiliza esse mesmo coletor e preserva o ultimo estado
quando a consulta nao fornece dados suficientes para uma validacao conclusiva.
VPNs e firewalls usam a identidade cadastrada da regional. Os codigos de tunel
distinguem Ceara (`T018`), Ceara 2 (`T024`) e Control Nanuque (`T062`), enquanto
novas unidades no formato `REG_CONTROL_<UNIDADE>` sao associadas pelo sufixo
completo. O vinculo automatico exige uma correspondencia exata e unica; VPNs de
unidades ainda nao cadastradas permanecem sem regional, em vez de serem alocadas
por aproximacao em outra unidade. A tela de detalhes lista as VPNs do mesmo estado
operacional do mapa.

A aba de Antenas UniFi le diretamente `data/unifi.json`, renovado pelo botao
Atualizar Antenas. O snapshot operacional compartilhado nao substitui essa coleta,
pois pode ser anterior a uma atualizacao isolada; a conciliacao de manutencao do
Zabbix continua aplicada sobre os dados atuais da controladora.

Ao alterar o codigo ou o nome de uma regional, links descobertos automaticamente
para a identidade anterior sao descartados e procurados novamente no FortiManager.
Links manuais sao preservados. Termos genericos como `CONTROL`, `CTRL` e `CNTRL`
nao bastam para associar equipamentos de unidades diferentes. Para essas novas
regionais, o inventario atual do FortiManager prevalece sobre IPs e caches antigos.
A VPN legada `T060/MCO` acompanha tanto a chave atual `REG_CONTROL_MACEIO` quanto
a antiga `REG_CONTROL_MCO`, priorizando a chave atual.

Os cards da pagina Regionais reclassificam firewalls pela identidade atual do
device, mesmo quando o snapshot foi salvo em uma regional antiga. O resumo de cada
card tambem apresenta switches e VPNs IPsec, com status e limite de dois itens.
No resumo de switches, o IP e exibido como identificador principal, com o nome
usado apenas quando o equipamento nao possui IP.
Na Infraestrutura, todas as regionais cadastradas aparecem na listagem de
switches, inclusive quando ainda nao possuem host group correspondente no
Zabbix. O vinculo usa apenas a identidade do codigo/nome do grupo; descricoes e
estados nao podem emprestar switches de outra regional. Quando coexistirem os
grupos antigo e novo, `REG_CONTROL_*` tem prioridade.
Nos detalhes da regional, o conjunto de indicadores superiores inclui tambem a
quantidade de VPNs IPsec e permite navegar diretamente para a secao de tuneis.
Os snapshots de VPN e firewall sao carregados e agrupados uma unica vez por acesso
a pagina, evitando releituras para cada regional durante o login/redirecionamento.

- Atualize este `README.md` e o README do modulo afetado em cada entrega relevante.
- No README do modulo, mantenha recursos atuais no corpo e planos apenas no
  topico final de futuras melhorias, sem apresentar pendencias como implementadas.
- Documentos ativos descrevem apenas o comportamento atual.
- Relatorios de implementacoes concluidas e versoes antigas ficam em
  `docs/archive/`.
- Antes de mover um arquivo, verifique imports, subprocessos, arquivos `.spec`,
  tarefas do Windows e referencias Markdown.
