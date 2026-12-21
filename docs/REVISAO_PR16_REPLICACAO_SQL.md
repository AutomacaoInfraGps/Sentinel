# Revisão do PR 16: coleta unificada de Replicação AD

PR: https://github.com/RooseveltAndrade/Sentinel/pull/16

Head revisado: `d860fe73b436e03b534a2399f90ef442b533382e`.
Main integrada: `bcbfc986097494df6c95e707fbae6250f61ae260`.
Branch local: `codex/pr16-replication-sql`.

O PR reúne resumo e diagnósticos no gerenciador existente e encaminha a atualização manual para uma execução em segundo plano. A integração da main ocorreu sem conflitos de arquivos. A seleção PostgreSQL existente, a revisão esperada na publicação e a recusa de fallback local foram preservadas. O intervalo continua sendo 300 segundos após o fim de cada ciclo.

## Correções encontradas na revisão

- A tela não associa ao resumo SQL um relatório privado antigo sem resumo do mesmo ciclo. Antes, esse caso escapava da conferência de correspondência. O resumo SQL continua disponível, com o diagnóstico da incompatibilidade.
- Falhas na leitura inicial da autoridade ou na publicação SQL são registradas no estado privado da tentativa e expostas na consulta de andamento. A conclusão da coleta não é apresentada como confirmação de publicação. Falha ou conflito SQL não dispara publicação legada.
- Quando não há resumo para publicar, a tentativa fica parcial e informa que a última versão confirmada foi preservada.
- O teste visual usa inventário e resumo sintéticos em vez de depender de uma exportação privada ausente no checkout.
- O pacote de validação apontava para `scripts/replicacao/test_rigel.py`, que não estava versionado. O iniciador agora usa o módulo incluído `preview_report.py`. A interface do pacote apenas relê o resultado; requisições HTTP não acionam novas coletas nem publicação SQL. A coleta inicial é exclusiva do comando executado manualmente no Rigel.

## Verificações locais em 21/12/2026

- Suíte de replicação: 247 testes aprovados, sem ignorados, com respostas sintéticas e fronteiras SQL simuladas. Inclui publicação concorrente, falha de commit, ausência da autoridade e recusa de diagnósticos não correspondentes.
- Teste adicional do pacote: aprovado. Gerou e extraiu o ZIP em pasta temporária, conferiu o manifesto, executou a bateria portátil sintética e verificou GET/POST da prévia sem instalar o Sentinel nem consultar AD/SQL.
- Edge headless: 35 controladores sintéticos, três origens, associação sem duplicação, alerta do resumo preservado, horário de Brasília em navegador com outro fuso, cards, layout móvel e atualização assíncrona aprovados.
- `git diff --check`: aprovado.

Nenhuma coleta real, chamada de atualização ao AD, publicação em produção ou mudança de backend foi executada nesta revisão. Os diagnósticos detalhados continuam em `instance/replication-ad/report.json`, enquanto o resumo usa a autoridade PostgreSQL já existente. Este PR não migra esses detalhes privados para uma nova tabela SQL.

## Publicar as correções no PR existente

O merge da main e as correções estão preparados na cópia isolada abaixo. As mudanças da main já preparadas no merge são esperadas; o checkout original de desenvolvimento foi preservado.

```powershell
& {
    Set-Location 'C:\Users\roosevelt.pimentel\Automacao\instance\reviews\pr16-replication'
    if ((git branch --show-current) -ne 'codex/pr16-replication-sql') { throw 'Confira a branch.' }
    git diff --cached --check
    if ($LASTEXITCODE -ne 0) { throw 'Confira as alteracoes.' }
    git commit -m 'Integra main e corrige consistencia SQL da coleta de replicacao AD'
    if ($LASTEXITCODE -ne 0) { throw 'Commit falhou.' }
    git push origin HEAD:enhancement/replicacao-ad
    if ($LASTEXITCODE -ne 0) { throw 'Push falhou.' }
}
```

Esse comando atualiza o PR 16; não integra a main nem faz deploy no Rigel. Se a branch remota avançar, revise e integre os novos commits sem force push. Depois da integração do PR, atualize e reinicie o serviço pelo procedimento existente, sem coleta ativa. Preserve flags, credenciais e banco já migrado. Confira a atualização manual, a atualização automática e o resumo SQL após a conclusão do ciclo real; não repita a carga da migração.
