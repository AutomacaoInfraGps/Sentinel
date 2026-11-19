# Monitoramento de contas — pacote consolidado

O parâmetro existente `-AccountScope` habilita todas as funções abaixo no mesmo
worker. Sem inventário, o fluxo de grupos continua operando como antes. Não há
novo serviço, dependência Python ou tarefa agendada para cada tipo de evento.

## Escopo e identidade

Somente contas habilitadas do inventário efetivo: usuários da OU de sistemas e
administradores, com exclusão de logistica01–03. A lista é atualizada a cada ciclo.
O banco mantém também as contas sem atividade para permitir consulta da lista
completa; contas retiradas do inventário ficam inativas, preservando seu histórico.

Um SID válido é a identidade principal. Sem SID ou com S-1-0-0, a conta precisa
corresponder a um alias único do inventário: SAM com domínio conhecido, UPN
completo ou nome qualificado. Para 4768/4771/4776 sem domínio, o computador de
origem deve pertencer ao domínio DNS do inventário. Nomes ambíguos, domínios
estranhos e SIDs fora do escopo são filtrados, sem consulta ambígua ao AD.
O sincronizador inclui domínio DNS e NetBIOS; inventários anteriores podem
inferir esses nomes pela OU. Inventário inválido pausa a coleta sem perder cursor.

## Eventos e contagem

- 4624: logon bem-sucedido; não significa necessariamente login interativo.
- 4625: falha de logon, incluindo Status/SubStatus.
- 4768: solicitação de TGT; sucesso ou falha pelo Status.
- 4771: falha de pré-autenticação Kerberos.
- 4776: validação NTLM; sucesso ou falha pelo Status.
- 4740/4767: registro de bloqueio/desbloqueio explícito.

Autenticações são persistidas com origem, IP, estação, tipo de logon, pacote,
códigos de resultado, horário UTC e horário de recebimento. Identidade nativa do
evento impede duplicar o mesmo registro reenviado pelo WEF. Eventos futuros em
mais de cinco minutos são colocados na quarentena operacional existente.
Negociação Kerberos 0x19 fica no histórico e não aumenta falhas.

A janela é móvel de uma hora, com início exclusivo e fim inclusivo. Duas falhas
geram aviso preventivo; três ou mais geram aviso crítico. O envio ocorre na
mudança de patamar, sem uma mensagem por falha adicional. A expiração da janela
permite novos avisos. Um sucesso não apaga o histórico da janela.

Não existe identificador universal da tentativa entre 4625, 4771 e 4776.
**O indicador usa a maior contagem de falhas por Event ID na janela, sem somar
protocolos.** Isso evita inflar os avisos pela soma de registros relacionados,
mas é uma medida conservadora, não uma contagem exata de tentativas únicas:
tentativas distintas distribuídas entre protocolos podem ser subestimadas.
São expostos também os totais por Event ID para consulta e auditoria. A cobertura
nas fontes continua determinando quais autenticações são observáveis.

Registros atrasados são armazenados, mas não fazem o estado retroceder nem
disparam avisos antigos. Contagens de consulta incorporam esses registros; novos
eventos atuais reavaliam o patamar. O banco preserva contagem e estado após reinício.

## Bloqueios e sinais

Três falhas não marcam a conta como bloqueada. O estado é atualizado por 4740,
4767 ou consulta AD após 65 minutos. São permitidas até duas consultas extras,
com intervalo de cinco minutos: três consultas por bloqueio, incluindo falhas
de comunicação. O contador é persistido no SQLite e sobrevive a reinícios.
Após o limite, as consultas cessam e o último estado continua visível; se o AD
confirmou bloqueio na última consulta, `lockout_checks_exhausted` indica o limite.
Indisponibilidade mantém `ad_unavailable` e nunca confirma desbloqueio. Um novo
bloqueio confirmado inicia outro ciclo; duplicados não reiniciam o contador.
A consulta nunca desbloqueia uma conta. Uma resposta antiga não sobrescreve um
bloqueio novo.

Decisão do responsável em 18/11/2026: a observação real da consulta após 65 minutos
não será exigida como etapa de homologação. O limite de três consultas foi
implementado localmente; a atualização do worker no servidor é uma etapa separada.

Tentativas posteriores a um bloqueio registrado são sinalizadas enquanto não há
evidência de desbloqueio. Essa associação não prova que a conta ainda estava
bloqueada no instante da tentativa, pois a expiração automática não gera 4767. Uma rejeição
4625/4776 com 0xC0000234 também comprova rejeição por bloqueio naquele evento,
sem afirmar o estado atual do AD. Kerberos 0x12 isolado é ambíguo. Eventos de
bloqueio/desbloqueio atrasados reconciliam as marcações já armazenadas.

Há sinais de IP público e falhas provenientes de três ou mais origens distintas
na janela. Um IP público não comprova ataque externo; a classificação não usa
geolocalização nem reputação. IPv4 mapeado em IPv6 é normalizado. IP ausente ou
inválido não é inferido. Bloqueio, desbloqueio, rejeição durante bloqueio e origem
pública geram avisos pela mesma fila; os dois últimos são limitados a um aviso
por conta e tipo em uma hora. Limiares preventivo/crítico têm avisos próprios.

O desbloqueio constatado por consulta tem origem explicitamente identificada e
Event ID interno 0: não se inventa um 4767 nem a hora/causa exata do desbloqueio.

## Histórico, sino e entregas

Alertas usam a fila existente com snapshot persistido, reserva de tentativa e
retentativas independentes por canal/destinatário. Dry-run persiste o histórico
e os alertas para consulta, sem criar entregas ou enviar mensagens.
O leitor de alertas e o adaptador do sino distinguem grupos de contas e preservam
as severidades warning, critical e info. A autorização existente é mantida.
A tela `/admin-logins` integra as abas Fortinet e Active Directory ao shell do
Sentinel, com consultas autenticadas somente leitura em `/api/admin-monitor/ad`.
Os históricos ficam separados e os detalhes das contas são carregados sob demanda.
O sino apresenta somente o tipo do alerta, a conta e os registros de falha da
hora anterior ao alerta. Esse total inclui os diferentes Event IDs armazenados;
o limiar de detecção continua usando a maior contagem por Event ID. IP, origem,
severidade e data/hora não são repetidos no corpo da notificação. O horário e
a criticidade permanecem nos metadados do sino. O link contém o SID e abre os
detalhes da conta ativa; contas fora do escopo recebem uma mensagem explicativa.
O resumo do sino não altera os snapshots completos ou as mensagens da fila Graph.
Para homologação local interativa, executar da raiz do Sentinel:

```powershell
.\venv\Scripts\python.exe scripts/preview_admin_monitor.py --port 5088
```

Abrir `http://127.0.0.1:5088/admin-logins?area=ad`. A aplicação de simulação é
isolada, usa somente contas e eventos fictícios e banco temporário, sem carregar
o ambiente corporativo. Os botões simulam falhas, bloqueio e avanço de 65 minutos
através do worker real. Nenhuma tarefa do Rigel é modificada. A autenticação e
a autorização da aplicação normal permanecem obrigatórias; a simulação não é
uma opção de bypass do servidor corporativo.

Consultas locais somente leitura, sem exigir `--dry-run`:

```powershell
.\.venv\Scripts\python.exe .\alertad.py accounts 'C:\AlertAD-Test\data\coleta-smoke.db' --limit 100 --offset 0
.\.venv\Scripts\python.exe .\alertad.py authentications 'C:\AlertAD-Test\data\coleta-smoke.db' --limit 100 --offset 0
.\.venv\Scripts\python.exe .\alertad.py lockouts 'C:\AlertAD-Test\data\coleta-smoke.db' --limit 100 --offset 0
```

`authentications` e `lockouts` também aceitam `--account-sid`. As consultas paginam até 500 registros
por página; usar offset para consultar toda a lista. `accounts` mostra contagem
do dia em Brasília, indicador da última hora, último evento, sinais e estado de
bloqueio com horário e erro de verificação. `status --dry-run` mantém a sintaxe
anterior e inclui totais de autenticações e contas monitoradas.

## Homologação e implantação

O novo pacote migra o esquema 5/6 para 7, preservando eventos, entregas, checkpoints
e histórico de bloqueios. A migração é transacional e recusa versões futuras.
O consumidor do Sentinel deve acompanhar a versão do worker ao usar o mesmo banco.
Não há reversão automática: restaurar conjuntamente código e backup do banco.
Retenção continua desativada até aprovação da janela real de replay.

O responsável confirmou a atualização integral da HML no esquema 7, incluindo
backup, Smoke e retomada contínua. Guia histórico mais recente e resultados
consolidados em [ALERTAD-ATUALIZACAO-HML.md](../../docs/ALERTAD-ATUALIZACAO-HML.md).
Validação local: 237 testes do núcleo, 45 testes Sentinel e percurso JavaScript
integrado aprovados. Aceite visual geral confirmado em 19/11/2026.

A publicação de produção segue PR revisado e integrado, seguido de git pull
pelo dono do Sentinel, conforme
[ALERTAD-INSTALACAO-PRODUCAO.md](../../docs/ALERTAD-INSTALACAO-PRODUCAO.md).
Não instalar por cópia de ZIP nem editar código no servidor. Troca de identidade
permanece fora desta entrega e Graph real fica com o outro administrador.

Referências: [4768](https://learn.microsoft.com/en-us/previous-versions/windows/it-pro/windows-10/security/threat-protection/auditing/event-4768),
[4776](https://learn.microsoft.com/en-us/previous-versions/windows/it-pro/windows-10/security/threat-protection/auditing/event-4776),
[4625](https://learn.microsoft.com/windows/security/threat-protection/auditing/event-4625).
