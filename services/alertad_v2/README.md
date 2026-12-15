# AlertAD V2

Monitoramento de autenticações, bloqueios e validade de senhas de contas
genéricas, de serviço e administrativas do Active Directory.

O módulo apresenta o acompanhamento na aba Active Directory do Monitor de
Admins e na central de notificações do Sentinel.

## Funcionamento

O worker lê eventos do canal local `ForwardedEvents`, persiste os registros
em lotes e processa as regras de detecção. A coleta de eventos recentes tem
prioridade e continua durante a recuperação do histórico após uma parada.

Eventos, filas e checkpoints são persistidos em SQLite. O processamento é
idempotente: reler o mesmo evento não repete seus efeitos. Eventos atrasados
são considerados sem fazer o estado da conta regredir. Perdas de retenção
no log do Windows são registradas como lacunas.

As consultas ao AD e a publicação dos dados da interface têm executores
separados da captura.

## Eventos monitorados

| Evento | Descrição |
|---|---|
| 4624 | Logon bem-sucedido. |
| 4625 | Falha de logon. |
| 4768 | Solicitação de ticket Kerberos, com resultado pelo status. |
| 4771 | Falha de pré-autenticação Kerberos. |
| 4776 | Validação de credenciais, com resultado pelo status. |
| 4740 | Bloqueio de conta. |
| 4767 | Desbloqueio de conta. |

## Regras de detecção

- **Falhas de acesso:** janela móvel de uma hora; duas falhas geram aviso preventivo e três ou mais geram aviso crítico. A avaliação usa a maior contagem por tipo de evento.
- **Bloqueio:** identificado por evidência própria. Cada novo bloqueio pode gerar outro alerta para a mesma conta.
- **Tentativa após bloqueio:** identifica falhas após o bloqueio ou com código explícito de conta bloqueada, com controle de repetição do aviso por uma hora.
- **Negociação Kerberos:** status `0x19` não incrementa os totais de sucesso ou falha.
- **Exceção Fortinet:** mantém registros, totais, bloqueios e validade, mas suprime avisos de falhas de acesso, incluindo tentativa após bloqueio.

Os totais diários representam eventos recebidos, não logins únicos. A
deduplicação identifica o mesmo evento Windows; não funde registros distintos
de protocolos ou DCs diferentes.

## Validade de senhas

A consulta ao AD ocorre uma vez ao dia. A atualização manual permite uma
consulta extra para reconhecer alterações, como renovação da senha.

A validade é obtida dos atributos do AD, respeitando a política aplicada à
conta. Senha sem expiração e troca obrigatória têm estados próprios.

- Senhas próximas do vencimento e expiradas permanecem visíveis na tela.
- Não são gerados avisos antecipados de vencimento.
- Avisos de senha expirada começam a partir do **sétimo dia de expiração**.
- A renovação encerra o ciclo de avisos anterior.

As verificações de bloqueio são agendadas após 65 minutos e, se necessário,
em mais duas consultas com intervalo de cinco minutos.

## Interface

- Gráfico mensal de alertas e ranking das cinco contas com mais alertas no mês, separados por tipo.
- Listas de contas bloqueadas e senhas expiradas, com três nomes visíveis e indicação das demais.
- Filtros por situação e ordenação pelos cabeçalhos da tabela.
- Contagens de autenticação, validade e situação de cada conta.
- Detalhes paginados com rolagem interna e cabeçalho fixo.
- Notificações resumidas no sino, com acesso aos detalhes da conta.
- Atualização manual idempotente e indicação de indisponibilidade da coleta.

Os gráficos contabilizam alertas, inclusive ocorrências diferentes da mesma
conta. A interface utiliza a visão publicada pelo worker; não consulta o AD
diretamente.

## Notificações

As notificações são registradas de forma persistente, com controle de
repetição. O sino apresenta os alertas de conta e direciona aos seus detalhes.

A política de avisos de senha expirada segue estas regras:

| Canal | Frequência a partir do sétimo dia de expiração |
|---|---|
| Teams | Uma mensagem diária com o resumo de todas as contas elegíveis e os dias de expiração de cada senha. |
| E-mail | Um aviso inicial por ciclo e resumo às sextas-feiras enquanto houver contas elegíveis. |

Na sexta-feira, o resumo pode cobrir o aviso inicial. A atualização manual
dos dados não repete os avisos já registrados.

O resumo do Teams é único por dia, independentemente da quantidade de contas.
Contas com senha renovada deixam de integrar os próximos resumos. O sino e
os gráficos mantêm os registros por conta.

## Estrutura

```text
alertad_v2/
|-- scripts/             # execução, diagnósticos e validação
|-- src/alertad_v2/
|   |-- windows_source.py    # leitura do Event Log
|   |-- isolation.py        # isolamento do leitor
|   |-- capture.py          # formação de lotes
|   |-- journal.py          # evidências, filas e checkpoints
|   |-- recovery.py         # recuperação histórica
|   |-- detection.py        # regras e efeitos idempotentes
|   |-- integrated.py       # totais diários e detalhes
|   |-- directory_tasks.py  # agendas e intenções de aviso
|   |-- directory_service.py # executor AD
|   |-- mailbox.py          # pedidos de atualização manual
|   |-- web_projection.py   # dados da interface
|   |-- publication.py      # publicação periódica
|   `-- runtime.py          # coordenação e saúde
`-- tests/               # testes automatizados
```

## Requisitos e configuração

Requisitos: Windows, Python 3.11 ou superior, `pywin32`, módulo PowerShell
`ActiveDirectory` e acesso de leitura aos eventos e ao AD. O diretório de
estado e os logs precisam permitir gravação pela identidade do worker.
O arquivo de escopo define as contas monitoradas e é carregado na
inicialização. Os eventos encaminhados pelos controladores de domínio devem
estar disponíveis no canal `ForwardedEvents` do host de coleta.

O worker executa continuamente por tarefa agendada, com saída e erros em
logs separados. Uma única instância deve utilizar cada diretório de estado.
A saúde informa heartbeat, avanço da captura, filas, recuperação, falhas e
estado dos executores.

## Testes

Da raiz do repositório, com as dependências Python do projeto e Node instalado:

```powershell
python -B services/alertad_v2/scripts/validate_release.py
```

A validação cobre captura, recuperação, persistência, idempotência, detecção,
agendas AD, integração web e regressões do frontend. Utiliza fontes simuladas
e bancos temporários, sem consultar o AD ou enviar mensagens.

## Dados e segurança

O conteúdo bruto de eventos processados é mantido por 48 horas e os detalhes
de autenticação por sete dias. A limpeza automática usa lotes pequenos,
preservando eventos pendentes, checkpoints, chaves de deduplicação, bloqueios,
alertas e totais dos gráficos. As chaves e os resumos continuam ocupando espaço;
a retenção reduz o volume de conteúdo completo, sem limitar todo o histórico.

O espaço liberado é reutilizado pelo SQLite; o tamanho dos arquivos no disco
não diminui automaticamente. A [manutenção de retenção](../../docs/ALERTAD-V2-RETENCAO.md)
permite inspecionar o espaço e executar uma limpeza offline da base existente.

O estado inclui bancos de captura, efeitos, rotinas AD e pedidos manuais,
além dos arquivos de saúde e publicação. Bancos, auxiliares SQLite, backups,
logs, escopo real de contas e configurações locais não devem ser versionados.

Preservar o estado e os checkpoints nas atualizações. Backups offline devem
incluir os arquivos auxiliares SQLite. Não remover journals ou editar a saúde
para contornar falhas. Credenciais não são armazenadas no código do módulo.
