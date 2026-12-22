# AlertAD — publicação por pull request e Git

Fluxo definido pelo responsável em 19/11/2026:
**desenvolvimento → PR → revisão/aprovação → merge → git pull no Rigel → retomada**.
O dono do Sentinel executa a publicação. Não editar código, integrar patches nem
copiar arquivos do ZIP sobre a aplicação no servidor. Este documento substitui
integralmente o roteiro anterior de cópia manual.

O aceite visual geral foi confirmado. Os comandos abaixo são instruções para o
administrador; não foram executados pelo agente. O PR ainda precisa ser criado,
revisado e integrado. Esta documentação não afirma merge ou implantação.

## 1. Preparar o PR no desenvolvimento

Branch atual observada: `feature/AlertasAD-v2`. A branch de destino de produção
deve ser confirmada com o dono do Sentinel; não presumir `main` ou `master`.

Incluir no PR somente AlertAD e sua integração:

- alterações em `web_config.py`, revisadas e resolvidas no desenvolvimento;
- adaptadores `services/alertad_notifications.py`, `services/alertad_monitoring.py`
  e `services/fortinet_monitoring.py`;
- núcleo, launcher/scripts e documentação pertinentes em `services/alertad_v1/`;
- `templates/admin_logins.html`, `templates/components/admin_fortinet.html`,
  `static/admin_monitor/` e `static/notifications/notifications.js`;
- testes correspondentes, simulação local e documentação final desta entrega.

Revisar o diff, incluindo arquivos novos ainda não rastreados. Não usar `git add .`:
selecionar explicitamente somente os arquivos que pertencem ao AlertAD.
Não incluir bancos, output de testes, ZIPs, configurações preenchidas, credenciais,
venv, inventários ou caches de autenticação.

Fazer commit/push dos arquivos selecionados, abrir o PR para a branch de produção
e resolver conflitos no desenvolvimento. Revisar o arquivo compartilhado inteiro
no contexto da branch de destino antes do merge. O servidor não é ambiente para
resolver conflito ou completar código.

Evidências disponíveis: 237 testes do núcleo na última execução, 45/45 testes
Sentinel, regressões JavaScript e percurso integrado de 46 requisições, além do
aceite visual geral. Os testes foram locais e sintéticos; Graph real fica com o
outro ADM. Depois de qualquer resolução que altere comportamento, repetir as
verificações afetadas antes de aprovar o PR.

## 2. Registrar a versão que o administrador vai publicar

Após merge, o responsável pelo PR fornece ao dono do Sentinel:

- link/número do PR e branch de produção;
- SHA completo do commit aprovado na branch de produção (considerar o SHA gerado
  pelo merge/squash, não apenas o último commit da feature);
- este MD e a janela acordada;
- alterações operacionais necessárias, se houver, sem transmitir segredos.

O ZIP prod-r1 anterior é apenas um snapshot de referência. Não é o mecanismo de
publicação. Não seguir os roteiros de cópia que estavam dentro daquele ZIP.

## 3. Conferência no Rigel, antes da janela

PowerShell elevado. Preencher branch e SHA com os valores informados pelo PR:

```powershell
$ErrorActionPreference = 'Stop'
$app = 'C:\Automacao'
$branchProducao = 'PREENCHER_BRANCH_DE_PRODUCAO'
$commitAprovado = 'PREENCHER_SHA_COMPLETO_APOS_MERGE'
if ($branchProducao.StartsWith('PREENCHER') -or $commitAprovado -notmatch '^[0-9a-fA-F]{40}$') {
    throw 'Informar a branch e o SHA aprovados no PR antes de continuar.'
}
Set-Location -LiteralPath $app
if ((git rev-parse --show-toplevel).Trim().Replace('/', '\') -ine $app) {
    throw 'Diretório diferente do repositório esperado.'
}
if ($LASTEXITCODE -ne 0) { throw 'Falha ao localizar o repositório.' }
$currentBranch = git branch --show-current
if ($LASTEXITCODE -ne 0 -or $currentBranch -ne $branchProducao) {
    throw 'Servidor não está na branch de produção combinada. Não trocar automaticamente.'
}
$workingChanges = git status --porcelain
if ($LASTEXITCODE -ne 0 -or $workingChanges) {
    throw 'Há alterações locais ou falha na consulta Git. Resolver pelo fluxo de desenvolvimento antes da publicação.'
}
git fetch origin
if ($LASTEXITCODE -ne 0) { throw 'Falha no fetch.' }
$remoteCommit = git rev-parse "origin/$branchProducao"
if ($LASTEXITCODE -ne 0 -or $remoteCommit -ne $commitAprovado) {
    throw 'A ponta da branch remota difere da versão aprovada. Confirmar a entrega.'
}
$commitAnterior = git rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw 'Falha ao registrar a versão anterior.' }
```

`git status` deve estar limpo. Se não estiver, não fazer stash, reset, clean,
commit ou resolução de conflito no servidor. Encaminhar as diferenças ao dono
para incorporá-las no desenvolvimento e revisar o PR. Não compartilhar arquivos
locais que contenham configurações ou segredos.

Confirmar tarefa `AlertAD-Production`, mesma identidade, settings e banco reais:
`C:\ProgramData\Sentinel\AlertAD\config\settings.prod.json` e
`C:\ProgramData\Sentinel\AlertAD\data\alertad.db`.
Conferir o argumento `AccountScope` se a produção ainda não coleta autenticações
por escopo. Qualquer mudança dos argumentos deve constar previamente no PR/plano,
com o caminho real confirmado pelo ADM; não usar inventário simulado.

Não alterar WEF, DCs, HML, identidade, credenciais ou política Graph nesta entrega.
Se existir configuração AlertAD ainda ausente no Sentinel de produção, o dono
precisa conferir as chaves documentadas em `services/alertad_v1/INTEGRACAO_SENTINEL.md`
e `MONITORAMENTO_CONTAS.md`, sem versionar seus valores privados.

## 4. Parar os componentes na janela combinada

O repositório possui `servico_web.ps1` com ações `stop`, `start` e `status`.
O dono deve confirmar que esse é o mecanismo usado no Rigel e preservar porta,
PublicBase, nomes de tarefa/serviço e demais parâmetros da instalação.
Se a hospedagem for outra, usar o procedimento operacional já adotado.
Não executar install/uninstall nem criar uma nova tarefa de inicialização.

```powershell
# Usar somente se este for o gerenciador efetivo da instalação.
& '.\servico_web.ps1' -Action stop
if ($LASTEXITCODE -ne 0) { throw 'Parada do site não confirmada.' }
$task = Get-ScheduledTask -TaskName 'AlertAD-Production'
if ($task.State -eq 'Disabled') { throw 'Tarefa já estava desabilitada. Confirmar o estado desejado com o ADM.' }
$taskXml = Export-ScheduledTask -TaskName 'AlertAD-Production'
Disable-ScheduledTask -TaskName 'AlertAD-Production' | Out-Null
if ($task.State -eq 'Running') { Stop-ScheduledTask -TaskName 'AlertAD-Production' }
```

Conferir que o site e o worker pararam de fato, inclusive eventuais supervisores.
Não parar tarefas HML, o sincronizador nem todos os processos Python do servidor.

## 5. Backup e ponto de recuperação

Guardar o commit anterior e um backup operacional protegido. Código será
publicado pelo Git; o backup não será usado para aplicar patches no servidor.
Preservar configurações privadas, baseline, ambiente e argumentos das tarefas.
O backup abaixo inclui a aplicação completa e pode consumir espaço significativo.

```powershell
$worker = Join-Path $app 'services\alertad_v1'
$python = Join-Path $worker '.venv\Scripts\python.exe'
$db = 'C:\ProgramData\Sentinel\AlertAD\data\alertad.db'
$settings = 'C:\ProgramData\Sentinel\AlertAD\config\settings.prod.json'
foreach ($file in @($python, $db, $settings)) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw 'Confirmar os caminhos reais antes de continuar.' }
}
$backup = Join-Path 'C:\ProgramData\Sentinel\AlertAD\backups' ('pre-pr-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $backup | Out-Null
$commitAnterior | Set-Content -LiteralPath (Join-Path $backup 'commit-anterior.txt')
$commitAprovado | Set-Content -LiteralPath (Join-Path $backup 'commit-aprovado.txt')
$taskXml | Set-Content -LiteralPath (Join-Path $backup 'AlertAD-Production.xml') -Encoding UTF8
Copy-Item -LiteralPath $app -Destination (Join-Path $backup 'Sentinel') -Recurse
Copy-Item -LiteralPath (Split-Path -Parent $settings) -Destination (Join-Path $backup 'config') -Recurse
& $python -B -c "import sqlite3,sys; from pathlib import Path; s=sqlite3.connect(Path(sys.argv[1]).resolve().as_uri()+'?mode=ro',uri=True); t=sqlite3.connect(sys.argv[2]); s.backup(t); result=t.execute('PRAGMA integrity_check').fetchone()[0]; t.close(); s.close(); sys.exit(0 if result=='ok' else 1)" $db (Join-Path $backup 'alertad.db')
if ($LASTEXITCODE -ne 0) { throw 'Backup SQLite falhou. Não atualizar.' }
```

Backup deve ter acesso restrito e permanecer no servidor. A API SQLite inclui
os dados de WAL; cópia isolada do arquivo em uso não substitui esse procedimento.
Não usar banco ou backup de HML na produção.

## 6. Atualizar exclusivamente com git pull

```powershell
Set-Location -LiteralPath $app
git pull --ff-only origin $branchProducao
if ($LASTEXITCODE -ne 0) { throw 'Pull não foi concluído. Não resolver conflitos no servidor.' }
$commitInstalado = git rev-parse HEAD
if ($LASTEXITCODE -ne 0 -or $commitInstalado -ne $commitAprovado) {
    throw 'Commit instalado difere do aprovado. Manter componentes parados e confirmar com o dono.'
}
$workingChanges = git status --porcelain
if ($LASTEXITCODE -ne 0 -or $workingChanges) { throw 'Árvore de trabalho não está limpa após o pull.' }
```

Sem cópia de ZIP, substituição manual de `web_config.py`, aplicação de patch,
merge manual ou edição de código em produção. Se o pull não for fast-forward,
interromper e resolver a origem do desvio no fluxo de desenvolvimento.
O `git pull` publica os arquivos versionados aprovados, inclusive o worker
integrado em `services/alertad_v1`, adaptadores, templates, JS e CSS.

## 7. Conferir o banco com tudo parado

```powershell
$env:PYTHONPATH = $app + ';' + $env:PYTHONPATH
& $python -B (Join-Path $worker 'alertad.py') status $db
if ($LASTEXITCODE -ne 0) { throw 'Status/migração falhou. Manter componentes parados.' }
& $python -B (Join-Path $worker 'alertad.py') diagnose $db --settings $settings
if ($LASTEXITCODE -ne 0) { throw 'Diagnóstico falhou. Manter componentes parados.' }
```

Esperado: esquema 7, modo `production`, configuração válida e histórico/
checkpoints preservados. Esses comandos podem migrar o banco local; só devem
rodar depois do backup. Não iniciam worker, AD ou Graph. Não usar `--dry-run`
no banco produtivo, `init-db` ou `InitializeAtEnd`.
Não reinstalar venv/dependências por rotina: se o PR incluir uma alteração de
dependência, ela precisa estar declarada e validada antes da janela.

## 8. Colocar a versão no ar e conferir

```powershell
# Confirmar o mesmo gerenciador/parâmetros usados na parada.
& '.\servico_web.ps1' -Action start
if ($LASTEXITCODE -ne 0) { throw 'Inicialização do site não confirmada.' }
& '.\servico_web.ps1' -Action status
```

Conferir login/autorização, AD, contas, sino, links, ícones, rolagem e paginação;
Fortinet, filtros e baseline. Voltar à aba Fortinet não força atualização;
o botão manual permanece. Usar Ctrl+F5 para atualizar os assets do navegador.
Manter `offline=False` na coleta conforme decisão aprovada.

Combinar a retomada do worker com o outro ADM: mensagens reais pendentes podem
ser enviadas ao iniciar a tarefa. Preservar a política atual de envio/identidade.

```powershell
Enable-ScheduledTask -TaskName 'AlertAD-Production' | Out-Null
Start-ScheduledTask -TaskName 'AlertAD-Production'
Get-ScheduledTask -TaskName 'AlertAD-Production' | Select-Object TaskName, State
```

Conferir Running, ciclos novos no log e avanço normal dos checkpoints, sem
provocar falhas de senha/bloqueios reais. A observação de 65 minutos foi dispensada.
Registrar PR, SHA anterior/novo, backup, horário real e resultado da conferência.
Não registrar publicação como concluída antes desse retorno do dono do Sentinel.

## 9. Recuperação

Em falha, parar componentes afetados e preservar o estado/logs da tentativa.
A preferência é corrigir ou reverter a alteração no desenvolvimento, aprovar
PR de recuperação e publicar o commit correspondente pelo mesmo fluxo Git.

Se a recuperação imediata exigir o commit anterior, o dono deve usar o processo
de rollback já aprovado para o servidor e a versão registrada no backup; este
roteiro não autoriza reset/clean ou descarte de alterações locais.

Migração de banco exige avaliar compatibilidade antes de voltar código. Se for
necessário restaurar SQLite, preservar o estado posterior ao backup e restaurar
com todos os leitores/escritores parados, sem misturar WAL/SHM de outro estado.
Voltar banco pode perder histórico ou repetir mensagens já enviadas; coordenar
com o ADM Graph. Não recriar banco, limpar entregas ou reinicializar checkpoints.


## Extensão de validade de senhas — ainda sem ativação de envios

A implementação local de 26/11/2026 está descrita em
services/alertad_v1/MONITORAMENTO_CONTAS.md. Não acrescentar opções à tarefa de
produção nesta etapa. MonitorPasswordExpiry habilita somente consulta diária e
projeção no sino; EnablePasswordExpiryDelivery é uma liberação adicional dos
registros para envio e deve continuar ausente até o dono do Sentinel autorizar.
Testes reais de Teams, e-mail e Graph pertencem exclusivamente a esse responsável.
Não houve teste de canal, envio real ou mudança de tarefa/servidor pelo agente.

O botão Atualizar também permite consulta manual extra de validade, independente
da rotina diária e sem gerar novas entregas por causa do clique. Ele registra um
pedido para o worker, sem consultar AD pela identidade do site. Antes da publicação,
homologar o worker atualizado com MonitorPasswordExpiry e a permissão da identidade
web para gravar esse pedido no SQLite e em seu diretório (WAL/SHM). Endpoints de
leitura permanecem somente leitura; o novo POST escreve apenas o controle do pedido,
sem criar/migrar banco. Se a rotina estiver desabilitada ou sem confirmação recente,
o site informa a impossibilidade de solicitar a consulta. A opção
EnablePasswordExpiryDelivery continua separada e desativada até liberação do dono.
