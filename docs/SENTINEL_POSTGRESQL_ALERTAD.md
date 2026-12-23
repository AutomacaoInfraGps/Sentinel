# AlertAD V1 e V2: levantamento para PostgreSQL

O responsavel confirmou em 23/12/2026 que as duas versoes precisam continuar
funcionando. A integracao web atual da main prefere a projecao V2 quando seu
opt-in esta habilitado; isso nao encerra o worker V1. Migrar persistencia nao
autoriza substituir um worker pelo outro, reiniciar cursores ou reenviar alertas.

## Primeira conferencia no Rigel

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\audit_alertad_source.ps1' -Leve
}
```

O wrapper consulta tarefas candidatas sem exportar nomes, contas ou comandos.
Nao executa, pausa, habilita ou modifica tarefas. Uma tarefa em Running nao
comprova saude, entrega ou instancia efetivamente ligada a tela.

O auditor Python le `environment.json`, somente para as secoes `alertad` e
`alertad_v2`, e considera overrides do ambiente do console. Isso nao comprova
o ambiente efetivo da web ou de wrappers de tarefas. Nao importa config.py,
Flask, workers nem classes de armazenamento. O JSON completo nao e exportado.

Sao examinados os caminhos declarados no console e candidatos documentados:
V1 em `C:\ProgramData\Sentinel\AlertAD\data\alertad.db`; V2 em
`C:\AlertAD-Test\v2-integrated` e `C:\AlertAD-Test\v2-state`. Esses candidatos
V2 incluem homologacao: sua presenca nao os transforma em producao. Nenhuma
busca recursiva de bancos ou leitura de scripts de tarefas e executada.
Se o deployment usa outro caminho, ele precisa ser identificado antes do corte;
os argumentos `--v1-database` e `--v2-state-dir` permitem auditar um caminho
local absoluto conhecido, sem publica-lo no retorno.

## Escopo da leitura

V1: schema 7, eventos, entregas, checkpoints, aliases, ocorrencias e estados de
contas/autenticacao/bloqueio. Retorna apenas contagens e modo production/dry_run.
V2: capture.db (schema 3), effects.db e directory.db (schemas 1/2), mais
web_commands/commands.db (schema 1). Inclui tabelas exclusivas do perfil integrado.
Nao transforma notices/outbox em entregas realizadas nem valida regras de AD.

Com -Leve, cada tabela/estado e contado ate mil registros; quando existem mais,
o nome fixo da tabela/estado aparece na lista acima_limite_contagem. O numero
mil nessas listas e um limite inferior, nunca um total exato. Valores de estados
desconhecidos nao sao exportados. Os estados V2 done/partial sao reconhecidos;
done de um job nao significa entrega de mensagem.

Para capture, sao lidos os dois contadores de fila mantidos pelo produtor; o
auditor nao reconta work_items por done. Eles sao declaracoes do banco, nao
uma prova independente de consistencia com os trabalhos. Nem o modo completo
faz esse scan; a validacao integral fica para copia isolada consistente.

Cada banco e aberto com mode=ro, query_only e trusted_schema desabilitado.
O authorizer permite apenas contagens, estados fixos e o modo V1; bloqueia
payloads, comandos de escrita e ATTACH. Identidades/application_id e versoes
sao conferidas antes da inspecao. O inventario de tabelas nao substitui uma
validacao integral das colunas, vinculos, cursores ou conteudos para migracao.

A leitura tem orcamento de dois segundos por banco e 250 ms para lock; recusa
fontes acima de 16 GiB, schemas acima de 256 tabelas, caminhos remotos,
redirecionados ou com hard links, inclusive sidecars. Falhas sao sanitizadas.
Uma fonte ausente nao e criada. WAL comprometido e visivel; nao usar immutable.
SQLite pode utilizar bookkeeping WAL/SHM, mesmo sem gravacoes logicas.
Cada banco tem sua transacao de leitura; nao ha snapshot atomico entre bancos.
Limites podem exigir uma estrategia posterior para uma fonte maior ou ocupada.
O codigo de falha agora distingue timeout, bloqueio e recusa do authorizer e
informa a etapa fixa; nao devolve mensagens SQLite ou valores sensiveis.

O resultado nao informa contas, SIDs, XML, payloads, bookmarks, tokens, destinos,
nomes de tarefas, caminhos ou segredos. Nao acessa PostgreSQL, DPAPI ou AD;
nao envia mensagens, reinicia processos ou altera selecao de backend.

## Continuacao apos o levantamento

Confirmar os caminhos/configuracoes efetivos de cada worker e da web, incluindo
perfis HML separados. Em seguida, definir o modelo SQL e ensaiar copia isolada
com comparacao integral. Preservar deduplicacao, posicoes de captura, streams,
fila, claims, tentativas, resultados incertos e intencoes de entrega de cada
versao. Ativacao exige fronteira segura entre escritores e consumidores;
o levantamento nao autoriza corte ou limpeza das fontes.

## Retorno inicial do Rigel em 23/12/2026

Tarefas V1 e V2 estavam habilitadas/executando. A configuracao do console
habilitava ambas; V1 schema 7 foi lido em production, com 42 eventos,
210 entregas sent, 42 aliases e um checkpoint. O V2 configurado tinha
8.032.388 capture_events/work_items e 7.933.773 event_details; capture/effects
terminaram sem confirmacao da leitura. O erro anterior era generico e nao
permite atribuir a falha a timeout ou permissao sem nova conferencia leve.
directory e commands foram lidos; seus estados anteriormente agrupados como
outros precisam da classificacao corrigida. Outro candidato V2 schema 1 tambem
foi encontrado, sem provar que esteja ativo. Nao somar, fundir ou eliminar essas
fontes. As contagens sao de snapshots separados; sua diferenca nao mede backlog.
