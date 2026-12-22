# AlertAD — atualização controlada de HML

Entrega: 19/11/2026. Validação visual confirmada pelo responsável nesta data.
Pacote: `AlertAD-atualizacao-20261119.zip` e arquivo `.zip.sha256` correspondente.

## Estado e referência vigente

Este é o último guia dos pacotes de HML, mantido como documentação da atualização
já concluída pelo responsável em 19/11/2026. Não representa uma nova pendência
nem uma instrução para repetir a instalação. Pacote preservado no workspace:
`output/infra-alertad/AlertAD-atualizacao-20261119.zip`, com SHA-256
`124c61c4118be3becb15b65827165366c2a692f9ed1ab15e7961c1afb74ef70e`.

Produção segue o fluxo PR → revisão → merge → git pull pelo dono do Sentinel,
documentado em [ALERTAD-INSTALACAO-PRODUCAO.md](ALERTAD-INSTALACAO-PRODUCAO.md).
Não copiar arquivos do pacote para publicar produção. Conteúdo de interface e
referências dentro do ZIP representam a versão histórica dessa entrega HML.
Os ajustes posteriores de interface seguem pelo PR, não pela reexecução da HML.

## Escopo da atualização de HML

Atualizar somente o worker de HML em `C:\AlertAD-Test\app`, preservando o banco
`C:\AlertAD-Test\data\coleta-smoke.db`, configurações, inventário, venv e logs.
O banco já foi confirmado no esquema 7; esta entrega mantém esse esquema.

O responsável confirmou que existe somente o site de produção no Rigel.
Portanto, **não copiar `sentinel/` ou `review/` para `C:\Automacao` nesta etapa**.
A interface validada localmente está reservada para atualização posterior.
Não alterar `AlertAD-Production`, sua identidade ou o sincronizador.
Graph real está fora da homologação; os envios ficam com o outro administrador.
Os comandos abaixo são para o responsável executar no Rigel, não foram executados
pelo agente. Não provocar falhas de senha ou bloqueios de contas reais para testar.

## Conteúdo do pacote

- `worker/`: código completo do worker, scripts, exemplos e documentação.
- `sentinel/`: módulos do AlertAD e arquivos da interface compatíveis entre si;
  reservados para a futura atualização do Sentinel.
- `review/web_config.py` e `review/web_config.patch`: referência para revisão da
  aplicação compartilhada. Não substituir esse arquivo em produção sem comparar
  as alterações existentes no servidor e obter autorização para essa etapa.
- `HOMOLOGACAO-LOCAL.md`: resultados e escopo dos testes.
- `SHA256SUMS.json`: hashes dos arquivos; `RELEASE.json`: identificação da entrega.

Nenhum banco, configuração preenchida, credencial, inventário, cache, log ou
ambiente virtual foi incluído. Mantido somente o pacote HML desta entrega;
pacotes anteriores e relatórios intermediários foram removidos na limpeza.

## 1. Copiar, conferir e extrair

Copiar ZIP e `.sha256` para `C:\AlertAD-Test\pacotes`. No PowerShell elevado:

```powershell
$ErrorActionPreference = 'Stop'
$zip = 'C:\AlertAD-Test\pacotes\AlertAD-atualizacao-20261119.zip'
$expected = ((Get-Content -LiteralPath ($zip + '.sha256') -Raw).Trim() -split '\s+')[0]
if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ine $expected) {
    throw 'Hash do ZIP divergente. Não atualizar.'
}
$stage = Join-Path 'C:\AlertAD-Test\staging' ('20261119-' + [guid]::NewGuid().ToString('N'))
Expand-Archive -LiteralPath $zip -DestinationPath $stage
$manifest = Get-Content -LiteralPath (Join-Path $stage 'SHA256SUMS.json') -Raw | ConvertFrom-Json
$stageRoot = [IO.Path]::GetFullPath($stage) + '\'
foreach ($item in $manifest.PSObject.Properties) {
    $file = [IO.Path]::GetFullPath((Join-Path $stage $item.Name))
    if (-not $file.StartsWith($stageRoot, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Caminho fora da pasta de preparação.'
    }
    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ine $item.Value) {
        throw 'Arquivo divergente do manifesto. Não atualizar.'
    }
}
Write-Host 'Pacote conferido. Nenhuma instalação alterada.'
```

Usar a mesma janela para os próximos blocos, preservando `$stage`. Se houver
erro em qualquer etapa, interromper e preservar os arquivos e o banco.

## 2. Parar somente HML e fazer novo backup

```powershell
$db = 'C:\AlertAD-Test\data\coleta-smoke.db'
$app = 'C:\AlertAD-Test\app'
$python = Join-Path $app '.venv\Scripts\python.exe'
foreach ($file in @($db, $python, 'C:\AlertAD-Test\config\settings.hml.json',
                     'C:\AlertAD-Test\contas-escopo\contas-escopo.json')) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) {
        throw 'Arquivo obrigatório da instalação HML não encontrado.'
    }
}
foreach ($name in @('AlertAD-HML-Continuous', 'AlertAD-HML-Smoke')) {
    $task = Get-ScheduledTask -TaskName $name
    Disable-ScheduledTask -TaskName $name | Out-Null
    if ($task.State -eq 'Running') { Stop-ScheduledTask -TaskName $name }
}
$running = Get-CimInstance Win32_Process | Where-Object {
    $_.Name -match '^python(w)?\.exe$' -and $_.CommandLine -like ('*' + $db + '*')
}
if ($running) { throw 'Há processo usando o banco HML. Não copiar o código.' }
$backup = Join-Path 'C:\AlertAD-Test\backups' ('pre-20261119-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $backup | Out-Null
Copy-Item -LiteralPath $app -Destination (Join-Path $backup 'app') -Recurse
Copy-Item -LiteralPath 'C:\AlertAD-Test\config' -Destination (Join-Path $backup 'config') -Recurse
& $python -c "import sqlite3,sys; from pathlib import Path; s=sqlite3.connect(Path(sys.argv[1]).resolve().as_uri()+'?mode=ro',uri=True); t=sqlite3.connect(sys.argv[2]); s.backup(t); t.close(); s.close()" $db (Join-Path $backup 'coleta-smoke.db')
if ($LASTEXITCODE -ne 0) { throw 'Backup SQLite falhou. Não atualizar.' }
Write-Host "Backup de HML concluído: $backup"
```

Se o processo HML não encerrar imediatamente, aguardar e repetir somente a
conferência antes de prosseguir. Não encerrar processos ou tarefas de produção.
O backup pode conter segredos locais: protegê-lo e não enviar seu conteúdo ao chat.

## 3. Copiar o worker e executar Smoke

```powershell
Get-ChildItem -LiteralPath (Join-Path $stage 'worker') -Force |
    Copy-Item -Destination $app -Recurse -Force
$env:PYTHONPATH = 'C:\Automacao;' + $env:PYTHONPATH
Set-Location $app
& '.\scripts\run_worker.ps1' `
    -Database $db `
    -Settings 'C:\AlertAD-Test\config\settings.hml.json' `
    -LogFile 'C:\AlertAD-Test\logs\conta-servico-smoke.jsonl' `
    -AccountScope 'C:\AlertAD-Test\contas-escopo\contas-escopo.json' `
    -DryRun -Once
if ($LASTEXITCODE -ne 0) { throw 'Smoke falhou. Manter HML parada e preservar o backup.' }
& $python '.\alertad.py' status $db --dry-run
if ($LASTEXITCODE -ne 0) { throw 'Status falhou. Não reiniciar HML.' }
```

Esperado: retorno zero, esquema 7 e `dry_run`, histórico preservado, sem ocorrências
novas inesperadas. **Não usar `InitializeAtEnd`**: o cursor existente deve continuar.
O Smoke usa fontes e consultas já configuradas; não envia Graph. Ele não substitui
a conferência das saídas. Não alterar settings ou reconfigurar o AD nesta etapa.

## 4. Retomar a tarefa contínua

Depois de conferir o Smoke, manter `AlertAD-HML-Smoke` desabilitada. Confirmar na
ação de `AlertAD-HML-Continuous` o banco de HML, `DryRun`, `AccountScope` e ausência
de `Once`/`InitializeAtEnd`, preservando os argumentos anteriores aprovados.

```powershell
Enable-ScheduledTask -TaskName 'AlertAD-HML-Continuous' | Out-Null
Start-ScheduledTask -TaskName 'AlertAD-HML-Continuous'
Get-ScheduledTask -TaskName 'AlertAD-HML-Continuous' | Select-Object TaskName, State
```

Conferir `Running` e ciclos novos no log após essa execução. A observação real dos
65 minutos não é condição de aceite, por decisão do responsável; as duas consultas
extras foram cobertas nos testes locais. Não concluir a atualização somente por
uma linha antiga de log ou pela existência do pacote.

## Recuperação e próxima etapa

Em caso de falha, manter somente HML parada, preservar evidências e restaurar
conjuntamente código e banco do mesmo backup após conferir os destinos.
Não apagar banco, recomeçar checkpoint ou improvisar mudanças em produção.

A publicação de produção será uma etapa separada, via PR e Git conforme o
roteiro de produção vinculado no início. Não copiar o conteúdo de sentinel/
ou review/ deste pacote histórico para instalar produção.

## Consolidação da validação

- HML: responsável confirmou execução integral do guia, incluindo backup,
  atualização, Smoke e retomada da coleta contínua; não repetida pelo agente.
- Núcleo AlertAD: 237 testes aprovados na última execução.
- Sentinel: 45/45 testes aprovados após atualizar a regressão de filtros.
- JavaScript real com DOM sintético e API/worker/SQLite locais: 46 requisições,
  filtros independentes, notificações, paginação sem repetir cabeçalhos e retorno
  à aba Fortinet sem atualização automática aprovados.
- Aceite visual geral confirmado pelo responsável em 19/11/2026.
- Graph real permanece com o outro administrador; observação real de 65 minutos
  dispensada. Nenhuma publicação em produção foi executada pelo agente.

Detalhes técnicos atuais e regras em services/alertad_v1/MONITORAMENTO_CONTAS.md.
Relatórios intermediários foram consolidados neste registro; testes e simulação
local permanecem disponíveis no repositório para repetição futura.

## Coleta reduzida para estudar correlação — 30/11/2026

O script único `scripts/collect_alertad_correlation.ps1` não exige o pacote de
captura anterior. Copiá-lo para `C:\AlertAD-Test\pacotes` no Rigel e executar:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File 'C:\AlertAD-Test\pacotes\collect_alertad_correlation.ps1'
```

Usa os caminhos documentados da HML/venv e saída em `C:\AlertAD-Test\coletas`.
Database, PythonPath e OutputDirectory podem ser informados explicitamente.
O padrão é selecionar cinco contas habilitadas com mais alertas em account_alerts
no período da captura anterior: de 25/11/2026 14:50:03.237363 UTC até 26/11/2026
14:50:03.237363 UTC. `-From` e `-To` permitem outra janela com fuso explícito,
limitada a 48 horas. `-TopAccounts` permite de uma a cinco contas.

O ranking conta alertas persistidos, não eventos brutos nem mensagens entregues;
desempates usam SID, sem exportá-lo. Contas sem alertas só entram se houver menos
de cinco contas com alertas; o ranking e a saída indicam esse caso explicitamente.
Contas desabilitadas não entram. A seleção usa o estado atual do inventário
persistido no banco, não uma consulta ao AD ou ao Task Scheduler.

Exporta todos os eventos de autenticação retidos na janela para essas contas,
sem o limite anterior de 50 mil. O ZIP contém events.jsonl e metadata.json,
além de gerar um SHA256 externo. Preserva tipo, horários do evento/recebimento,
número do registro, resultado, códigos, tipo/pacote de autenticação e relações
entre conta, IP, estação e computador de origem. Conta, IP e hosts recebem aliases
consistentes dentro do arquivo; endereços IPv4 representados como IPv6 são
normalizados antes da substituição. Ausências são contabilizadas, não preenchidas.
O event_key armazenado vira HMAC com chave aleatória que não é exportada. Não
exporta nomes/SIDs reais, configurações, mensagens livres, segredos ou fila Graph.

Abre somente a base HML esquema 7, com mode=ro, query_only e transação de leitura.
Não migra bancos, inicia workers ou chama AD/Graph. Usa leitura incremental para
limitar memória e prazo de dois minutos para a consulta/exportação; só disponibiliza
o ZIP completo após terminar. Durante a leitura há uso de CPU/disco e manutenção
do snapshot SQLite, que pode postergar checkpoint WAL ou commits em journal comum.
Não é uma coleta de impacto zero; a aplicação permanece com suas regras atuais.

Essa captura é específica para análise, não para o argumento --capture da prévia.
O banco não conserva XML bruto nem um identificador de transação compartilhado
entre todos os tipos de evento; portanto a futura correlação precisará distinguir
associações comprováveis de aproximações. Nenhum agrupamento ou redução foi
incorporado ao worker/interface nesta etapa. Validação local inicial: cinco testes
aprovados, cobrindo ranking, exclusão de desabilitadas, aliases, ausência de corte,
integridade da origem e execução nativa do PowerShell. Coleta no Rigel pendente.

### Conta específica e período do volume de 38.917 falhas

O mesmo coletor aceita `-AccountName`: substitui o ranking por uma busca exata,
sem diferenciar maiúsculas, no inventário persistido da HML. Permite conta hoje
desabilitada, recusa nome ausente/ambíguo e nunca troca silenciosamente para o
ranking. O nome é digitado no Rigel e não integra a exportação. Copiar a versão
atualizada do script para o Rigel antes de executar:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass `
    -File 'C:\AlertAD-Test\pacotes\collect_alertad_correlation.ps1' `
    -AccountName (Read-Host 'Nome da conta de servico') `
    -From '2026-11-26T09:00:00-03:00' `
    -To '2026-11-26T12:00:00-03:00'
```

O intervalo inclui margem ao redor dos registros visíveis entre 09:30 e 11:41
na captura anterior. Esses horários não comprovam início/fim do problema: a
captura anterior estava limitada aos 50 mil registros globais mais recentes.
Esta exportação por conta mantém todos os eventos retidos no intervalo escolhido.

No modo de conta explícita, metadata.json também recebe histórico de bloqueios
e alertas da conta na janela, com horários e identificadores de origem substituídos.
Esse contexto tem limite de cinco mil itens por tipo e sinaliza corte quando
atingido; os eventos de autenticação continuam sem limite de quantidade.
Os oito testes locais do coletor passaram, incluindo modo explícito, recusa de
conta inexistente, preservação das relações no contexto e conversão de fuso.
Não houve nova coleta no Rigel pelo agente nem alteração de regras do worker.

### Identificar o executável na origem — 30/11/2026

A captura SQLite não guarda ProcessName/ProcessId. O script único
`scripts/inspect_alertad_process.ps1` lê o log local Security da máquina suspeita
para a conta e o período de 26/11 das 09h às 12h. Copiar o script para essa máquina,
abrir PowerShell na pasta copiada com permissão de leitura do log e executar:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass `
    -File '.\inspect_alertad_process.ps1' `
    -AccountName (Read-Host 'Login da conta, sem dominio')
```

Opcionalmente, `-AccountDomain` restringe o domínio; `-From`/`-To` exigem fuso e
permitem até seis horas. Lê 4625/4648 e filtra pela conta cujas credenciais foram
usadas (TargetUserName), não pelo usuário que iniciou o processo (SubjectUserName).
Mostra no terminal executável, computador do evento, horário UTC e PID histórico.
Não grava arquivos, lê argumentos/segredos, enumera processos atuais, modifica
auditoria ou consulta hosts remotos. `-AsJson` apenas altera o formato do terminal.
O teto MaxScan limita eventos examinados e indica possível recorte incompleto.

O evento [4648](https://learn.microsoft.com/en-us/windows/security/threat-protection/auditing/event-4648)
pode informar o executável que tentou usar credenciais explícitas, sem comprovar
sucesso ou falha da autenticação. O [4625](https://learn.microsoft.com/en-us/windows/security/threat-protection/auditing/event-4625)
traz o processo informado na falha, que pode ser intermediário. Não atribuir a
causa só por aparecer um processo do sistema. PID vem de EventData/ProcessId,
nunca de System/Execution/ProcessID; um PID histórico não identifica um processo
atual. Investigação adicional pode usar o histórico
[4688](https://learn.microsoft.com/en-us/windows/security/threat-protection/auditing/event-4688),
que não é coletado por este script.

Ausência de eventos pode decorrer de auditoria, retenção ou encaminhamento.
`-LogName ForwardedEvents` serve apenas para registros já encaminhados ao Rigel;
não obtém logs da origem nem acrescenta 4648 à assinatura. O caminho preferido é
executar localmente na origem. Cinco testes com Get-WinEvent falso aprovados:
conta-alvo/PID corretos, domínio, XML inválido, teto de leitura, acesso negado,
nenhum evento e fuso explícito. Não houve leitura de logs corporativos pelo agente.

### Executar o inspetor a partir do Rigel por WinRM

Deixar `inspect_alertad_process.ps1` no Rigel em `C:\AlertAD-Test\pacotes`.
Usar o nome DNS/FQDN real da origem, com identidade autorizada ao endpoint
PowerShell remoto e ao log Security. O comando abaixo testa WinRM com Kerberos
antes da leitura; a resposta de Test-WSMan não comprova permissão de ler o log.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $origem = Read-Host 'Nome DNS/FQDN da maquina de origem'
    $conta = Read-Host 'Login da conta de servico, sem dominio'
    $inspectorPath = 'C:\AlertAD-Test\pacotes\inspect_alertad_process.ps1'
    if (-not (Test-Path -LiteralPath $inspectorPath -PathType Leaf)) {
        throw 'Copie o inspetor para o caminho indicado no Rigel.'
    }
    Test-WSMan -ComputerName $origem -Authentication Kerberos -ErrorAction Stop | Out-Null
    Invoke-Command -ComputerName $origem -Authentication Kerberos `
        -FilePath $inspectorPath -ArgumentList $conta -ErrorAction Stop
}
```

O arquivo permanece no Rigel: Invoke-Command executa seu conteúdo na origem e
devolve a saída. A consulta remota continua sendo a leitura local de 4625/4648,
no período padrão de 26/11 das 09h às 12h. Não depende de encaminhamento desses
eventos ao Rigel. Não altera WinRM, serviços, auditoria, TrustedHosts ou delegação
de credenciais. Nenhuma conexão remota foi testada pelo agente; depende do teste
executado pelo responsável. Em falha, identificar autenticação/transporte/permissão
antes de modificar configuração. A conexão pode funcionar e os eventos históricos
estarem ausentes; não tratar esse resultado como identificação do processo.

Referências: [Test-WSMan](https://learn.microsoft.com/en-us/powershell/module/microsoft.wsman.management/test-wsman?view=powershell-5.1)
e [Invoke-Command](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/invoke-command?view=powershell-5.1).

### Recorrência semanal da conta — 22 a 28/11/2026

O script único `scripts/collect_alertad_weekly.ps1` lê a base local de HML e
produz estatísticas da conta, sem WinRM, AD ou serviços da origem. Copiar para
`C:\AlertAD-Test\pacotes` no Rigel e executar:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass `
    -File 'C:\AlertAD-Test\pacotes\collect_alertad_weekly.ps1' `
    -AccountName (Read-Host 'Nome da conta de servico') `
    -StartDate '2026-11-22' -EndDate '2026-11-28'
```

O período inclui os sete dias inteiros em Brasília (UTC-03): início em 22/11
00h, fim exclusivo em 29/11 00h. EndDate é inclusivo. O script aceita até 14 dias
e usa os mesmos caminhos de HML/Python/saída documentados. Exige esquema 7 e
recusa conta ausente/ambígua, sem trocar silenciosamente de conta.

Saída: `C:\AlertAD-Test\coletas\AlertAD-semana-<data>-<id>.zip` e `.sha256`.
Contém metadata.json, daily.csv, minutes.csv e origins.csv. Há totais diários,
falhas/sucessos por tipo e código, pico de registros por minuto e origens por
dia com aliases consistentes. A maior contagem diária por tipo é uma métrica
comparativa; não representa logins únicos nem o limiar móvel de uma hora.
Não há corte de quantidade de registros nas estatísticas. Não exporta cada
evento bruto, nomes/SIDs reais, IPs, configurações ou mensagens livres.

Dias sem registros da conta recebem falhas N/D, não zero. O resumo distingue
ausência de registros de toda a base de ausência apenas para a conta. Presença
de outros registros no dia não prova que a conta era monitorada nem que a coleta
era contínua. Faixas de datas retidas e primeiro/último evento por dia ajudam a
delimitar o que pode ser concluído; lacunas não provam que o incidente foi pontual.

Somente SQLite mode=ro/query_only e snapshot de leitura. Pode consumir CPU/disco
e postergar checkpoints/commits durante as consultas; há prazo de três minutos
na leitura SQL. Não modifica worker, banco, auditoria ou envio de mensagens.
Somatórios são conferidos entre resumos diários, minutos e origens antes de
disponibilizar o ZIP. Se interrompido, nenhum arquivo parcial deve ser utilizado.

Validação local em 30/11: seis testes aprovados, incluindo PowerShell nativo,
limites de dia com microssegundos, inclusão de 28/11, dias ausentes versus zero
falhas observadas, pico por minuto, aliases entre dias, mais de 50 mil registros
sem corte e banco de origem preservado. Coleta real e conclusão sobre padrão
semanal ainda dependem da execução pelo responsável e dos registros retidos.

## Captura de leitura no Rigel para prévia offline — 26/11/2026

Esta etapa coleta dados para conferir a interface nova sem instalar worker,
reiniciar tarefas, modificar configurações ou testar canais Graph. O pacote
`AlertAD-coleta-Rigel-20261126-r3.zip` contém somente o coletor PowerShell, um
exportador Python independente e as instruções. Não contém dados do Rigel ainda.

Copiar o ZIP para `C:\AlertAD-Test\pacotes` e extrair para uma pasta nova:

```powershell
Expand-Archive -LiteralPath 'C:\AlertAD-Test\pacotes\AlertAD-coleta-Rigel-20261126-r3.zip' -DestinationPath 'C:\AlertAD-Test\coleta-rigel-20261126-r3'
powershell.exe -NoProfile -ExecutionPolicy Bypass -File 'C:\AlertAD-Test\coleta-rigel-20261126-r3\collect_alertad_preview.ps1'
```

O comando usa os caminhos já conhecidos do ambiente:

- Inventário: `C:\AlertAD-Test\contas-escopo\contas-escopo.json`.
- SQLite: `C:\ProgramData\Sentinel\AlertAD\data\alertad.db`.
- Python existente: `C:\Automacao\services\alertad_v1\.venv\Scripts\python.exe`.
- Saída nova: `C:\AlertAD-Test\coletas\AlertAD-captura-<data>-<id>.zip` e `.sha256`.

Caso algum caminho tenha mudado, informar `-AccountScope`, `-Database`,
`-PythonPath` e/ou `-OutputDirectory` com o caminho vigente. É necessário o
módulo ActiveDirectory e permissão da identidade executora para ler o inventário,
o banco e as propriedades AD consultadas. Não são solicitadas nem exportadas
credenciais. Não é necessário alterar o worker em execução.

O coletor faz `Get-ADDomain` para identificar o PDC e `Get-ADUser` por SID do
inventário habilitado: vencimento calculado pelo AD, última troca, exceções e
estado atual de bloqueio. Não assume prazo fixo de 90 dias. Falhas são indicadas
por conta anonimizada, sem exportar o texto interno da exceção.

O Python usa somente biblioteca padrão, abre o SQLite existente com `mode=ro`,
`query_only` e uma transação de leitura consistente; não importa o Sentinel,
não inicia worker, não cria/migra banco e não lê arquivos de configuração/segredos.
Aceita leitura dos esquemas 5, 6 e 7, sem migração. Seções ausentes são marcadas como indisponíveis. Exporta autenticações, histórico de bloqueios e alertas já
registrados das últimas 24 horas (`-Hours`, máximo 168). Cada conjunto tem limite
de 50 mil registros (`-MaxRecords`, máximo 200 mil); recortes incompletos são
marcados no JSON, na saída do coletor e no aviso da prévia.

Nomes e SIDs são substituídos por `conta.001` e identidades fictícias, sem arquivo
de correspondência. Não são exportados UPNs reais, IPs, estações, DCs, XML bruto,
mensagens livres, logs, configurações, tokens ou fila de entregas. Datas, contagens
e tipos de evento continuam representando a captura e devem ser tratados como
informação operacional interna. O ZIP resultante contém somente `capture.json`.

Trazer esse ZIP de captura para o workspace. Extrair somente o `capture.json`
em uma pasta local e iniciar a prévia com o Python de desenvolvimento:

```powershell
python -B scripts/preview_admin_monitor.py --capture 'C:\caminho\capture.json' --port 5107
```

Usar uma porta livre ou parar somente a prévia local anterior. A prévia é ligada
apenas em `127.0.0.1` e cria um SQLite temporário em modo dry_run. O horário fica
fixado no instante da captura para preservar a contagem dos dias e dos eventos.
O sino exibe os alertas capturados e a projeção da validade sem gerar entregas.
Simulações de login, avanço de tempo e troca de senha ficam desativadas nesse
modo. Atualizar relê a captura, sem consultar Rigel/AD. Fortinet continua fictício
e isso é indicado no banner; esta captura não coleta equipamentos Fortinet.

O banco da prévia é descartado ao encerrar o processo. A captura permanece no
arquivo fornecido pelo responsável; não adicioná-la ao Git. Uma nova situação
real exige executar outra coleta no Rigel. Essa conferência não substitui a
homologação do worker atualizado nem a validação de canais pelo dono do Sentinel.

Validação local do coletor em 26/11: 54 testes Sentinel/coleta aprovados, incluindo
PowerShell com cmdlets AD falsos, geração de ZIP/hash, omissão de identificadores
e mensagens, integridade do banco de origem, fidelidade das contagens na prévia,
validade, bloqueios, alerta de recorte e desativação de simulações/consultas reais
no modo captura. ZIP de ferramentas conferido contra os scripts e testado quanto
à integridade. Nenhuma coleta real foi executada pelo agente.

 Revisão r2 do coletor em 26/11: valida leitura, esquema e colunas SQLite antes de iniciar consultas AD. Diagnóstico informa fase, código e tipo de erro sem caminhos, traceback ou conteúdo dos registros. Extrair o pacote r2 em pasta nova, sem sobrepor a extração anterior. A falha relatada no Rigel ainda depende desse diagnóstico para identificar a causa; não migrar nem alterar o banco produtivo para executar a coleta.

 Revisão r3 em 26/11: suporte de leitura aos esquemas 5/6 com captura parcial explícita, preservando validação estrita do esquema 7. O banco padrão de produção retornou esquema 5 conforme saída informada pelo responsável. Isso não confirma o caminho usado pelo worker ativo. O guia registra a HML em C:\AlertAD-Test\data\coleta-smoke.db; para capturar essa base, informar -Database com esse caminho caso permaneça vigente. A tela identifica históricos indisponíveis sem tratá-los como zero eventos/OK. Validação local: 57 testes Sentinel/coleta e regressões JavaScript aprovados; banco sintético v5 preservado byte a byte e sem migração. Nova execução no Rigel pendente.
## Consulta detalhada por dia, DC e origem — 30/11/2026

Usar `scripts/inspect_alertad_origins.ps1` no Rigel. É um script único, sem pacote
ou dependências novas, que consulta somente o SQLite local em modo de leitura.
Não executa AD, DNS, WinRM, worker ou Graph, não migra o banco e não gera arquivos.
Os nomes e endereços reais aparecem no terminal; não publicar a saída sem revisão.

Copiar o script para `C:\AlertAD-Test\inspect_alertad_origins.ps1` e executar:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass `
    -File 'C:\AlertAD-Test\inspect_alertad_origins.ps1' `
    -AccountName 'Fortinet' -StartDate '2026-11-22' -EndDate '2026-11-26'
```

O banco padrão é `C:\AlertAD-Test\data\coleta-smoke.db`. O intervalo inclui ambos
os dias completos em Brasília e agrupa pelo horário da ocorrência, não pelo de
ingestão. Inclui somente registros de falha 4771/4776/4625 da conta solicitada.
Mostra totais do período por DC e origem, seguidos de dia → DC → origem, com
contagem por evento, IP/estação e status/substatus. Não limita a quantidade de
eventos; consulta possui prazo de 180 segundos. Datas podem abranger até 31 dias.
Ausência de linhas é informada como sem registros na base, não como coleta completa.

`source_computer` identifica o DC que registrou o evento. IP e estação vêm dos
campos da tentativa. O script não substitui origem ausente pelo nome do DC.
Sem um mapa, IP e estação não são automaticamente associados entre si ou a uma
regional. IPv4 e IPv4 mapeado em IPv6 são normalizados. Contagens são de eventos,
sem correlação entre protocolos e sem afirmar quantidade de logins independentes.

Para identificar regionais, criar opcionalmente um CSV UTF-8 local, com cabeçalho
`Origem,Regional` (também aceita ponto e vírgula), usando somente correspondências
confirmadas. Cadastrar separadamente os IPs e nomes de estação da mesma regional:

```csv
Origem,Regional
192.0.2.10,Regional A
servidor-a,Regional A
192.0.2.20,Regional B
```

Acrescentar `-MapCsv 'C:\AlertAD-Test\mapa-regionais.csv'` ao comando. Não é preciso
preencher o mapa para executar a primeira consulta. Mapeamentos contraditórios
entre o IP e a estação de um evento são destacados como conflito, sem duplicar
sua contagem. A opção `-AsJson` entrega a mesma consulta estruturada no terminal.

Validação local: cinco testes aprovados com banco e endereços fictícios, incluindo
execução nativa PowerShell, limites de dia, totais, conflitos e integridade do banco.
Execução no Rigel e análise dos resultados pelo responsável permanecem pendentes.

 Revisao de diagnostico em 30/11: consulta valida tabelas/colunas antes da agregacao e informa fase, codigo, esquema e identificador de erro SQLite, sem conteudo dos eventos. Sete testes locais aprovados. Causa da falha informada no Rigel ainda depende da nova linha de diagnostico; nao migrar banco nem interromper tarefas para executar a consulta.

## Exportacao para analise no Excel

A opcao `-CsvDirectory` grava cinco CSVs UTF-8 com BOM e separador ponto e virgula:
resumo DC/origem, detalhamento diario, IPs/estacoes, codigos e cobertura. E uma pasta
nova a cada execucao, sem sobrescrever saidas anteriores. Sao visoes dos mesmos
eventos: nao somar totais de arquivos diferentes. Dias sem registros ficam sem
quantidade na cobertura, em vez de representar zero falhas observadas. Um LEIA-ME
acompanha os arquivos. O Excel abre os CSVs; Ctrl+T habilita tabela com filtros.
Nao sao arquivos XLSX nem exigem Excel instalado no servidor para a exportacao.
A saida contem identificadores reais e deve permanecer no fluxo interno autorizado.
Campos de texto potencialmente interpretados como formulas recebem protecao.

Acrescentar ao comando, mantendo o caminho da copia recuperada quando aplicavel:

```powershell
-CsvDirectory 'C:\AlertAD-Test\Relatorio-Fortinet-01'
```

Validacao local: dez testes aprovados, incluindo exportacao nativa PowerShell,
reconciliacao dos totais, acentos/BOM, dias sem dados e protecao de texto no Excel.
## Leitura interrompida com erro 1734 — 30/11/2026

Running/0x41301 confirma execução da tarefa, não progresso da coleta. Logs com
query_failed/windows_error=1734 e events_read=0 invalidam a interpretação de
zero falhas como melhoria. O erro genérico não identifica sozinho a chamada exata.

Uma causa conhecida em leitores Windows Event Log é EvtNext com lotes maiores
que 31 em sistemas ocupados. A versão local passa a limitar cada chamada nativa
a 31, mantendo paginação, replay, checkpoints e limite lógico do worker.
Validação: 282 testes do núcleo aprovados; 24 do leitor, incluindo sobreposição
de 40 eventos com páginas nativas de 31 e continuidade sem saltar registros.

Para testar o contorno sem instalar código, na HML:

1. Encerrar somente AlertAD-HML-Continuous.
2. Preservar uma cópia de settings.hml.json e alterar apenas event_batch_size para 30.
3. Retomar a tarefa contínua e conferir ciclos novos no log, com leitura e
   persistência progredindo e sem novas falhas 1734.

Na versão anterior, EvtNext recebe limite+1, portanto 30 resulta em 31 handles.
Não usar InitializeAtEnd, apagar checkpoints, limpar ForwardedEvents, migrar banco
ou alterar produção para esse teste. A causa no servidor permanece hipótese até
a confirmação do resultado. Se persistir, investigar a etapa/API com diagnóstico
somente leitura. Correção local de código segue pelo fluxo normal de revisão.
## Diagnóstico por chamada do Event Log — 01/12/2026

Antes de mudar configuração por hipótese, usar `scripts/diagnose_alertad_eventlog.ps1`.
Copiar somente esse arquivo ao Rigel e executar no PowerShell. O script usa o
Python da própria HML em `C:\AlertAD-Test\app\.venv\Scripts\python.exe`, importa
o leitor já instalado e consulta o Event Log local a partir de uma leitura
somente leitura do checkpoint. Não instancia EventStore ou AlertWorker, não
migra SQLite, não persiste o cursor e não inicia/paralisa tarefas ou integrações.

Compara o lote lógico configurado, 30 e 1, em consultas independentes com o mesmo
checkpoint capturado no início. Informa tamanhos efetivos de EvtNext, chamadas,
API que falhou e código Windows, sem XML, bookmark ou mensagem crua de exceção.
Lê o primeiro erro 1734 presente no arquivo atual de log e mostra seu timestamp
UTC; isso não garante a primeira ocorrência histórica se houve rotação.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass `
    -File 'C:\AlertAD-Test\diagnose_alertad_eventlog.ps1'
```

Padrões: projeto, configuração, banco e log HML documentados neste guia; podem
ser informados por ProjectRoot, Database, Settings e LogFile. Não usar a cópia
antiga de investigação para diagnosticar o cursor atual do worker. Se a leitura
do SQLite falhar, o script interrompe sem tentar recuperar a base original.
Resultados obtidos com outra identidade Windows precisam considerar possíveis
diferenças de permissões em relação à tarefa. Eventos podem chegar ou expirar
entre os testes; diferenças isoladas não comprovam causalidade do lote.

Se 1734 ocorrer em EvtNext somente no lote grande, há evidência para testar o
contorno de lote menor. Se a falha for EvtQuery, EvtSeek ou EvtRender, investigar
a etapa identificada, sem atribuí-la automaticamente ao lote. O aumento do
tamanho máximo do log é um fato operacional a correlacionar por horário, não
uma causa comprovada. Data/hora dessa alteração ainda não foram informadas.

Validação local: três testes com API simulada, distinção entre falhas de EvtNext
e EvtQuery, integridade de banco/configuração, omissão de conteúdo e análise da
sintaxe PowerShell sem execução de consultas reais. Diagnóstico no Rigel pendente.
