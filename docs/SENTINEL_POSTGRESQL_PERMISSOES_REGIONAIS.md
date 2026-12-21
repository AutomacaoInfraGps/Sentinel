# Permissões regionais — levantamento para migração

## Estado desta etapa

O cadastro de vínculos de grupos a regionais ainda tem base estática em `regional_access.py`, complementada por três arquivos em `output/`: `regional_access_mappings.json`, `regional_access_discovered.json` e `regional_access_audit.json`. A origem das aprovações e exclusões não deve ser substituída por inferências do inventário AD.

Esta etapa prepara somente o levantamento. Não há schema, carga ou seleção de backend novo. A fila e o histórico da Revisão de Acessos já migrados em 052 permanecem fora de qualquer recarga.

## Conferência no Rigel

Depois de publicar e atualizar o código, execute pela conta do backend:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ine 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    $py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
    & $py -B -X utf8 scripts/database/audit_regional_access_source.py
    if ($LASTEXITCODE -ne 0) { throw 'Levantamento nao confirmado. Envie somente o retorno sanitizado.' }
}
```

O comando lê a atribuição literal `GROUP_REGIONALS` via AST, sem importar o módulo nem `config.py`. Nos arquivos existentes, conta vínculos adicionais, exclusões, duplicados exatos, sobreposições, grupos descobertos por estado, formatos das datas e eventos administrativos por ação. Valores desconhecidos são contados em categorias fixas; nomes, grupos, códigos, autores e IPs não são exportados.

Arquivos ausentes são informados como ausentes, sem criá-los. Isso não comprova que o cadastro está vazio ou já migrado. Arquivo inválido, chaves duplicadas, tamanho excessivo, falha de leitura ou redirecionamento por link/junction impedem confirmar a leitura correspondente. Campos desconhecidos exigem revisar o modelo antes da futura carga.

O resultado também informa a presença de BOM UTF-8: o leitor legado usa UTF-8 sem remoção de BOM e pode ignorar esse conteúdo. Um arquivo lido pelo auditor não deve ser promovido a autorização efetiva sem conferir o uso real pelo aplicativo.

Não há consultas PostgreSQL/AD, acesso a credenciais, importação do aplicativo, execução de jobs ou gravação de arquivos. As fontes são lidas separadamente e podem mudar entre leituras; o resultado não é um snapshot atômico nem comprova a fonte efetiva do processo web. Uma cópia congelada e a conferência dos leitores/escritores serão etapas próprias.

O histórico administrativo atual retém no máximo mil eventos. A contagem observada não comprova histórico completo de todas as alterações anteriores.

## Contratos para as próximas etapas

- Preservar a base estática, os vínculos adicionais e as exclusões separadamente, sem fundir nomes ou códigos por semelhança.
- Conservar a precedência atual: exclusões removem vínculos da base e um vínculo adicional pode prevalecer sobre a exclusão do mesmo par. A migração não deve mudar essa regra sem decisão explícita.
- Manter grupos descobertos, aprovação, datas e autores sem converter descoberta em autorização.
- Preservar as permissões de gerenciamento e o escopo de leitura. Indisponibilidade SQL não pode ampliar acesso ou restaurar silenciosamente uma lista antiga.
- Tornar alterações de vínculo e seus eventos administrativos consistentes em transação. Ensaiar com dados sintéticos e cópia isolada antes de qualquer ativação.

AlertAD V1/V2, estado da manutenção AD, artefatos da revisão, detalhes de replicação, SofIA e demais configurações continuam no escopo integral. Somente contatos SLA no Excel compartilhado e segredos DPAPI são exceções autorizadas.

## Validação local em 21/12/2026

Passaram 39 testes do levantamento de fontes, classificação de persistências, auditoria consolidada e conferência da migração 052. Incluem ausência de arquivos, dados malformados, chaves duplicadas, campos desconhecidos, BOM, datas, recusa de links/junctions e preservação dos arquivos e dos dados sensíveis.

O levantamento estático atualizado examinou 363 fontes Python/JS rastreadas, sem falhas de leitura/parse; as ocorrências são candidatas, não contagens de bases ativas. A auditoria consolidada agora inclui 052 e passa de 15 para 16 fronteiras, sem reativação ou recarga. A conferência desses adaptadores foi local e simulada; a consulta consolidada SQL e os três arquivos reais ainda precisam de execução no Rigel.
