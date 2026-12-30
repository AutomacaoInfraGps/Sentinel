# Piloto gMSA no SIRIUS

Executar `scripts/Test-SiriusGmsa.ps1 -Executar` em Windows PowerShell elevado
no RIGEL. Cria uma tarefa nova, sem gatilho recorrente, com a identidade
`GALAXIA\gmsaRigelMon$` e limite de tres minutos. Nao altera tarefas do
Sentinel, SQL, DPAPI, cadastro ou permissoes remotas. Nenhuma senha e pedida.

O logon `Password` da tarefa e o tipo utilizado para a senha gerenciada pelo
Windows, nao uma senha cadastrada pelo operador. A gMSA precisa estar
disponivel no RIGEL e autorizada para logon em lote; o piloto nao instala a
conta, altera GPO ou concede privilegios administrativos.

O worker e copiado para uma pasta restrita em
`C:\ProgramData\SentinelGmsaPilot`, com codigo gravavel somente por
Administrators/SYSTEM. A gMSA pode ler o codigo e gravar apenas na subpasta de
resultados. A tarefa e o relatorio ficam preservados para revisao. Para
consultar uma execucao ainda em andamento, usar `-Resultado <execucao>` com o
identificador de 32 caracteres impresso pelo comando.

O worker valida o SID/nome da propria identidade e o DNS de
`sirius.galaxia.local` contendo `10.254.12.11`. Testa ICMP por FQDN e IP
separadamente. ICMP nao autentica: bloqueio de ping nao equivale a falha WMI.

As consultas usam Windows PowerShell 5.1 `Get-WmiObject`, `root\cimv2`, DCOM,
`PacketPrivacy`, `Impersonate` e autoridade explicita
`Kerberos:GALAXIA\SIRIUS`. Nao informam `-Credential` e nao fazem retry NTLM.
Leem Win32_OperatingSystem, Win32_ComputerSystem, Win32_Processor,
Win32_LogicalDisk (DriveType=3) e Win32_Service. O relatorio inclui hardware,
contagens de servicos e a verificacao dos campos Name/State/StartMode, alem
das contagens do filtro Bitdefender usado atualmente pelo Sentinel. Zero
servicos Bitdefender nao significa falha se a consulta completa teve sucesso.
Erros sao apresentados por etapa/tipo/HRESULT, sem mensagem bruta de driver.
Em ManagementException, o relatorio inclui tambem `wmi_codigo` e
`wmi_codigo_hex` (ManagementStatus/WBEM). O HRESULT generico da excecao .NET
nao permite concluir que houve acesso negado; usar o codigo WMI especifico
antes de solicitar novas permissoes.

A versao `servicos-1` incorpora o detalhamento proposto no arquivo externo
revisado `Sentinel-Servicos-Diag.zip`. O ZIP nao e instalado nem executado:
as alteracoes estao no worker versionado e no harness de testes do projeto.
O launcher habitual continua sendo usado, sem pasta PilotoDiag paralela.

`consultas.servicos.diagnostico` informa `etapa`, `motivo`,
`consulta_concluida`, `quantidade`, `linhas_incompletas`, `sem_nome`,
`sem_estado` e `sem_modo_inicio`. Se a consulta ou leitura de propriedades
falhar antes da contagem terminar, campos nao apurados permanecem null.
Nao tratar null como zero. O diagnostico e passado explicitamente ao helper,
em vez de tornar Measure-Probe dependente de uma variavel externa.

Os testes simulados executam o corpo real das consultas com WMI substituido:
sucesso, erro WMI, lista vazia, campos incompletos, erro ao acessar propriedade,
erro na contagem Bitdefender e sucesso sem Bitdefender. Cada cenario faz uma
unica consulta de servicos. Kerberos, identidade, validacoes, codigo WMI e
ausencia de Bitdefender como condicao de falha permanecem preservados.
Esses testes nao comprovam permissoes ou coleta real; repetir o piloto no
Rigel com as permissoes atuais, sem ampliar grants a partir de suposicoes.

## Diagnostico servicos-2

O worker versionado incorpora os campos adicionais revisados do segundo ZIP,
mantendo o helper com parametro explicito e sem instalar pacotes externos.
Informa `linhas_completas`, `incompletos` (no maximo dez nomes de servicos e
campos faltantes), `detalhes_omitidos`, `bits_visivel` e `netlogon_visivel`.
Nao exporta DisplayName, PathName ou StartName dos servicos incompletos.

Os indicadores de visibilidade significam apenas que o nome foi retornado;
nao exigem estado Running nem comprovam existencia/ausencia fora da enumeracao.
`inventario_integral_validado` permanece false: nao ha comparacao com uma
referencia administrativa local. Mesmo quantidades iguais nao comprovam que
os conjuntos de servicos sao iguais. Uma futura conferencia deve comparar
identidades e considerar os horarios de coleta.

Um registro incompleto continua reprovando a etapa. Este pacote nao cria
estado PARCIAL no Sentinel nem muda o aceite do piloto. A eventual preservacao
de resultados parciais de producao exige um contrato separado de validade e
completude, sem converter invisibilidade em servico ausente/offline.

O harness passou dez cenarios sinteticos, incluindo 77 servicos com um
incompleto, limite de dez detalhes em doze incompletos e visibilidade de BITS
parado/Netlogon sem Bitdefender. Uma consulta de servicos por cenario; nenhum
acesso real a rede, gMSA, SCM ou alteracao de permissoes durante esses testes.

`piloto_confirmado=true` exige DNS, os dois pings e as cinco consultas WMI.
Falhas sao independentes: uma negacao de leitura de servicos nao vira lista
vazia de sucesso nem e ocultada por sucesso da coleta de hardware.

Este piloto confirma apenas a coleta nesse alvo sob essa identidade. Nao
comprova exclusividade de permissoes de leitura (nao tentamos iniciar/parar
servicos), todos os demais servidores, rotacao futura da senha, servico
Windows definitivo ou integracao com o Sentinel. Antes de retirar a conta
pessoal, integrar o coletor, validar o fluxo real e ampliar gradualmente os
alvos. O coletor nao pode herdar acesso ao cofre DPAPI de outra identidade.

Referencias: [gMSA e tarefas](https://techcommunity.microsoft.com/blog/coreinfrastructureandsecurityblog/windows-server-2012-group-managed-service-accounts/255910),
[WMI e autoridade Kerberos](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.management/get-wmiobject?view=powershell-5.1),
[permissoes remotas WMI/DCOM](https://learn.microsoft.com/en-us/windows/win32/wmisdk/securing-a-remote-wmi-connection).
