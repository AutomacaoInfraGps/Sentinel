# Configuracoes operacionais da Revisao de Acessos

## Fronteira identificada no codigo

A fila e o historico de execucoes ja usam a autoridade 052. Isso nao migrou
os seis JSONs operacionais em `instance/access_review/config`:

| Fonte | Leitores identificados | Contrato a preservar |
| --- | --- | --- |
| auditorias.json | settings.load_settings; runner; schedule; run_monthly | Areas habilitadas, defaults, limites de tentativas/timeout, retencao, tolerancia de parada e limpeza de evidencias |
| linux.json | settings.configuration_diagnostics; coletor web Linux | Enderecos das ferramentas, canal do navegador, TLS, viewport e timeout |
| admanager.json | settings.configuration_diagnostics; coletor web ADManager | Endereco, canal e comportamento HTTP/TLS ja configurado |
| firewalls.json | settings.configuration_diagnostics; coletor web de firewalls | Enderecos, ADOMs, canal, TLS, viewport e timeout |
| notifications.json | notifications.load_access_review_notifications | Habilitacao do sino; ausencia e false nao sao necessariamente equivalentes |
| sharepoint.json | sharepoint_publication.configuration | Habilitacao, destino e caminho; plano de publicacao nao pode mudar silenciosamente durante uma execucao |

`storage.collection_home` copia configuracoes e modelos para a pasta de uma
execucao atribuida. Migrar somente o leitor principal deixaria o PAD ou uma
execucao ja admitida consumindo outra configuracao. A proxima implementacao
precisa preservar a configuracao utilizada pela execucao e conferir ambos os
consumidores. Estas copias nao sao prova de autoridade SQL nem uma excecao
autorizada para manter dados operacionais fora do banco.

Configuracao do executor Automate vem de variaveis de ambiente; URLs assinadas
e segredos OAuth sao obtidos do cofre. O levantamento abaixo nao inspeciona
esse ambiente nem valida a identidade da sessao real. Nao deve copiar acessos
para SQL ou exigir novo cadastro de credenciais ja protegidas pelo DPAPI.

## Levantamento no Rigel, sem ativacao

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    $py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
    & $py -B -X utf8 scripts/database/audit_access_review_configuration_source.py
    if ($LASTEXITCODE -ne 0) { throw 'Levantamento nao confirmado. Envie o retorno.' }
}
```

Nao precisa reiniciar a web. O auditor le somente os seis arquivos fixos,
com limite de 1 MiB por arquivo, rejeicao de links/reparse points, chaves
duplicadas, valores nao finitos e profundidade/quantidade excessivas. Faz
uma segunda leitura para detectar alteracoes durante o exame; isso nao cria
snapshot atomico entre os arquivos nem entre web/PAD.

O JSON retorna presenca, estrutura, contagem de campos desconhecidos, formato
dos limites numericos, indicadores booleanos, classificacao de enderecos e
contagem de marcadores de segredo/referencia. Nomes, contas, URLs, query strings,
caminhos de destino e valores de segredos nao sao emitidos. As pastas de
credenciais, documentos, modelos, dados e manifests nao sao abertas. O
programa nao importa o aplicativo, resolve referencias, conecta ao SQL,
consulta ferramentas, executa jobs ou escreve arquivos.

`auditoria_confirmada` confirma apenas o levantamento das fontes encontradas.
Ausencia de arquivo nao significa migracao concluida. Validacao funcional
completa, classificacao de campos desconhecidos, validade das referencias e
origem efetiva dos processos continuam pendentes. A varredura de nomes de
campos nao comprova ausencia de segredo em texto arbitrario. Nenhum digest
de configuracoes potencialmente sigilosas e exportado.

## Proximo passo depois do retorno

Conferir os campos presentes no Rigel antes de definir o repositorio SQL e
os leitores de execucoes. Preservar defaults e semantica de ausencia, sem
normalizar enderecos/ADOMs ou alterar TLS/HTTP. Preparar simulacao e ensaio
isolado antes de selecionar SQL. Nada foi carregado ou ativado por esta etapa.
O checklist atual e a melhora de latencia da web ainda dependem da validacao
operacional em andamento; este levantamento nao os considera encerrados.
