# Diagnóstico local de desempenho da web

Os logs do Rigel na versão 923d0e8 registraram notificações em 13–22 segundos (o navegador cancela após 10 segundos), SQL/cofre acumulados em vários segundos e Regionais em 16–29 segundos. O trecho denominado `manutencoes` inclui a montagem dos cards; seu tempo não comprova que a consulta de manutenção é o gargalo. As métricas são inclusivas e não devem ser somadas indiscriminadamente.

O utilitário `scripts/database/diagnose_web_performance.py` não importa `web_config`, não inicia coletores, não altera flags e não exige reinício. Deve ser executado no Rigel de produção pela mesma conta Windows da web. Consulta somente contadores do Windows local e dados SQL existentes, usando o DPAPI SQL já configurado.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    $py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
    & $py -B -X utf8 scripts/database/diagnose_web_performance.py
}
```

O relatório contém CPU/memória e contagem/CPU agregada de Python, PostgreSQL e componentes Defender; três tempos separados de cofre/conexão/consulta; e perfil das funções de projeção de servidores/APs com evidências SQL já existentes. Não executa ping nem consulta controladora, AD ou dispositivos. Todos os dados das consultas ficam em memória e somente tempos/contagens/nomes de funções são exibidos. As funções do perfil aparecem com o nome do arquivo, sem caminho absoluto, argumentos, variáveis locais ou texto SQL.

As três conexões de teste usam transação somente de leitura e sempre rollback/close, inclusive sob falha de identidade. Os demais leitores continuam sujeitos às próprias validações de autoridade e vínculos. Falha de uma seção gera diagnóstico sanitizado e mantém as outras medições. O tempo da consulta inclui a conferência de identidade e `SELECT 1`; não é um benchmark da aplicação inteira.

O utilitário é um diagnóstico e não confirma correção da lentidão. Os testes locais usam conexões e evidências sintéticas; o perfil real depende do retorno do Rigel. Nenhuma medição retorna identidades, IPs, SSIDs ou credenciais.
# Perfil temporario da requisicao completa

O retorno nativo de 22/12 mostrou SELECT/identidade em 1--2 ms, conexoes
em 182--201 ms, cofre em 4--9 ms, projecao de 77 servidores em 324 ms e
216 APs em 833 ms. Sao medicoes isoladas: nao explicam por si as chamadas
completas de notificacoes em 13--22 segundos, nem medem o login AD.

Para medir as requisicoes reais, existe um perfil opcional, desabilitado por
padrao. Habilite depois do pull, na conta da web, no Rigel:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    @{
        enabled = $true
        expires_at = (Get-Date).ToUniversalTime().AddMinutes(15).ToString('o')
    } | ConvertTo-Json | Set-Content -LiteralPath '.\instance\web-performance-profile.json' -Encoding UTF8
    & '.\restart_web_service.ps1'
}
```

Isso reinicia somente a web pelo gerenciador existente; nao reinicia o banco.
Faca um login e abra Regionais. O sino consulta sua API automaticamente.
Depois envie as linhas:

```powershell
Get-Content -LiteralPath 'C:\Automacao\logs\web_task_stderr.log' -Tail 5000 -Encoding UTF8 |
    Select-String -SimpleMatch -Pattern '[request-profile]', '[performance]' |
    Select-Object -Last 15 -ExpandProperty Line
```

O perfil expira em 15 minutos e coleta no maximo duas amostras de cada
endpoint por processo: POST login, notificacoes e Regionais. Remover o arquivo
tambem impede novas amostras. Nao registra argumentos, formularios, cookies,
senhas, SQL nem variaveis locais: somente endpoint fixo, tempos, nomes de
funcoes e basenames de arquivos. Nao grava dumps de memoria ou arquivos pstats.
Nao inicia consultas remotas extras: observa a execucao normal da requisicao.

`cpu_thread_ms` mede CPU da thread atual; sua diferenca para o tempo total
inclui espera por IO, locks e escalonamento. Os perfis incluem o custo da
instrumentacao; nao sao benchmark sem sobrecarga. Tempos acumulados sao
inclusivos e nao devem ser somados. O perfil e interrompido no teardown
inclusive quando uma excecao impede a resposta. Nenhuma regra de acesso,
fonte de dados ou prazo do navegador foi alterado.
