# AlertAD — Testes locais para revisão

Executar numa cópia de desenvolvimento do Sentinel no Windows, com Python 3.11
e dependências do projeto no ambiente virtual. Os exemplos abaixo usam `python`
do ambiente já ativado; não instalam dependências. Node.js com `fetch` nativo é
necessário para as regressões JavaScript. PowerShell é usado por testes dos coletores.

Usar dados fictícios e bancos temporários criados pelos testes. Não copiar
environment.json, cofre, credenciais, bancos ou capturas de produção para executar
estes comandos. Não iniciar web_config.py, tarefas agendadas ou o worker real.
Executar somente os grupos listados; descobrir toda a suíte web indiscriminadamente
pode incluir testes legados que importam configuração privada.

## Núcleo do AlertAD

A partir da raiz do repositório, no PowerShell:

```powershell
Push-Location services/alertad_v1
try {
    python -B -c "import sys,unittest; sys.path[:0]=['src','.']; result=unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.discover('tests',top_level_dir='.')); sys.exit(not result.wasSuccessful())"
} finally {
    Pop-Location
}
```

Abrange persistência, deduplicação, eventos fora de ordem, bloqueios, validade de
senhas, fila de entregas simuladas, consulta manual, exceção da conta de integração,
leitor nativo e correlação experimental. Os clientes de AD e Graph são simulados.

## Integração web e ferramentas de investigação

Na raiz, executar os grupos isolados:

```powershell
python -B -m unittest discover -s tests/unit -p 'alertad_*_test.py'
python -B -m unittest discover -s tests/unit -p 'admin_monitoring_test.py'
python -B -m unittest discover -s tests/unit -p 'admin_monitor_fortinet_regression_test.py'
python -B -m unittest discover -s tests/unit -p 'notification_center_test.py'
python -B -m unittest discover -s tests/unit -p 'notification_firewall_license_test.py'
```

Os coletores são exercitados com SQLite e eventos fictícios; os testes PowerShell
usam comandos Windows simulados ou validam sintaxe sem consultar logs corporativos.
Arquivos de captura, relatórios e bancos produzidos durante os testes são temporários.
Não adicionar esses resultados ao Git.

## Regressões JavaScript sem servidor

```powershell
node --input-type=module -e "const m=await import('./tests/unit/admin_monitor_frontend_test.mjs'); for(const name of ['runOverviewRegression','runPasswordExpiryDisplayRegression','runAccountSortingRegression','runDetailPaginationRegression','runFortinetTabRefreshRegression','runGlobalRefreshRegression']) { await m[name](); console.log(name+': OK'); }"
```

Verifica resumo, listas, animações com movimento reduzido, ordenação, filtros,
paginação, ícones, retorno entre abas e atualização global com respostas simuladas.

## Percurso integrado opcional com dados fictícios

Primeiro terminal, na raiz:

```powershell
python -B scripts/preview_admin_monitor.py --password-expiry --port 5089
```

Essa aplicação usa Flask local, SQLite temporário e componentes simulados. Não é
a instância produtiva e não precisa de configurações corporativas. Não usar a
opção de captura real para este teste automatizado, pois ela desabilita a simulação.

Segundo terminal, na mesma pasta:

```powershell
node --input-type=module -e "const m=await import('./tests/unit/admin_monitor_frontend_test.mjs'); console.log(await m.runMonitorSimulation('http://127.0.0.1:5089',{passwordExpiry:true}));"
```

Encerrar somente o primeiro terminal com Ctrl+C ao concluir. O percurso usa o
JavaScript real com DOM sintético e API/SQLite locais; não equivale a teste de
navegador real, identidade Windows do servidor ou integração Graph.

## Critério de revisão

Os comandos devem terminar com sucesso, sem novas chamadas corporativas ou
mensagens reais. Aceite visual e homologação operacional são verificações distintas.
Permissões da identidade web e envios reais continuam sendo validados pelo dono
do Sentinel no ambiente autorizado. Não habilitar entregas para executar os testes.
