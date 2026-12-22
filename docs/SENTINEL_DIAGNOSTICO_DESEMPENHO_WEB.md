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
