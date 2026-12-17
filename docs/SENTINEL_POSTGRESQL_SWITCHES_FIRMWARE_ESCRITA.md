# Inventario nativo de firmware: preparacao da persistencia principal

## Fronteira atual

O inventario de versoes ainda e escrito em `switch_firmware_inventory`, no
SQLite `data/switch_updates/scheduled_updates.sqlite3`. O arquivo tambem guarda
agendamentos e historicos do modulo de atualizacao; migrar inventario nao
autoriza remover o arquivo, migrar jobs ou executar atualizacoes de equipamentos.

O espelhamento PostgreSQL 023/024 e seu worker ja foram homologados. Permanecem
validos e nao precisam de nova carga inicial. Seus diagnosticos de candidatos
nao aprovam vinculos de inventario com IDs do Zabbix ou regionais. As contagens
historicas documentadas em novembro nao afirmam o estado atual da producao.

O produtor `SwitchUpdateScheduler.record_firmware_identity` grava oito colunas:
host, switch_name, regional, ip_address, model, current_version, checked_at_utc
e source. A chave e o host textual nativo; IP, nome parecido ou ID Zabbix nao
substituem essa chave. `get_firmware_identity` e `list_firmware_inventory` leem
o inventario; o campo de apresentacao checked_at_brasilia e derivado na leitura,
sem substituir checked_at_utc original. A regra existente de preservar o modelo
mais longo em uma consulta posterior tambem precisa ser mantida na futura escrita.

## Conferencia antes de preparar a autoridade SQL

`audit_switch_firmware_inventory_source.py` usa o leitor SQLite restrito ja
existente, abrindo em modo readonly/query_only com authorizer. Consulta apenas
as oito colunas da tabela e verifica seu tipo no catalogo SQLite. Nao importa
o scheduler/configuracao web, nao consulta jobs, equipamentos, DPAPI, cache JSON
ou PostgreSQL. O leitor respeita transacoes WAL; bookkeeping SQLite de WAL/SHM
pode ocorrer sem mudanca logica. Sao aceitos no maximo 10 mil registros.

A saida contem contagens, categorias fixas de problemas e um digest global
somente quando a validacao esta completa. Nao exibe hosts, nomes, IPs, versoes,
modelos ou valores de origem desconhecidos. Textos, espacos, campos vazios e
datas sao preservados; nao ha conversao de fuso, fusao de identidades ou
normalizacao silenciosa. Instantes sem fuso, futuros ou invalidos, host/versao
ausentes, chaves inesperadas ou tipos invalidos bloqueiam a confirmacao.

Como SELECT SQLite nao garante ordem de linhas, o digest ordena uma copia por
host exato. Isso nao reescreve as linhas nem usa ordem como identidade. Uma
segunda leitura deve produzir o mesmo digest. Isso detecta mudancas entre as
leituras, sem afirmar snapshot atomico continuo ou imutabilidade futura.

O escopo sao essas oito colunas, nao uma copia completa do arquivo SQLite.
Inventario vazio/indisponivel exige conferencia, sem cria-lo automaticamente.
Uma consulta de versao nao comprova atualizacao executada, saude do switch ou
seu estado de conectividade. Nao se reaproveita o cache JSON de switches ja
aposentado para fabricar diagnosticos de vinculos desta nova captura.

No Rigel, depois de publicar:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    $py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
    & $py -B -X utf8 scripts/database/audit_switch_firmware_inventory_source.py
    if ($LASTEXITCODE -ne 0) { throw 'Conferencia de firmware nao confirmada. Envie o retorno.' }
}
```

Esta entrega nao seleciona backend ou altera escritores, leitores, jobs,
servicos e flags de firmware. O retorno real permite preparar repositorio,
integracao, ensaio isolado e corte do inventario sem repetir 023/024 ou alterar
a fonte de agendamentos. Contatos SLA continuam exigindo preservacao da
integracao com a planilha externa, e nao fazem parte desta etapa.

## Fonte confirmada e repositorio inativo

O retorno real do Rigel confirmou 140 registros, os oito campos preenchidos
em todos, horarios com fuso e origem declarada bulk_webui. Nao houve problemas
de validacao ou espacos externos, e as duas leituras concordaram. Digest:
`100156591ab5785441417a5afaa1957c8d0f724191b95afd400c3d89c628e298`.

A migracao 050 prepara uma autoridade privada separada: uma linha singleton
versionada com o inventario nativo. SELECT/INSERT e UPDATE das colunas
necessarias sao concedidos ao collector existente; PUBLIC/reader/api nao
recebem acesso e nao ha DELETE, nova conta ou mudanca das tabelas de jobs.
Isso nao cria vinculos com equipamentos, regionais ou pessoas.

`FirmwareInventoryRepository` inicializa somente destino vazio, exige que
o callback de conferencia da copia retorne exatamente True antes do commit,
e relê o resultado. Leituras usam transacao readonly REPEATABLE READ. Escritas
de consulta individual bloqueiam a linha com FOR UPDATE e atualizam somente
o host textual exato dentro do inventario, preservando os demais hosts. A
revisao global avanca por mudanca confirmada; consulta identica e idempotente.
Retornos do repositorio sao copias e nao expoem o inventario via repr.

A atualizacao individual preserva o modelo anterior quando mais longo, como
o produtor SQLite atual; versao e os outros campos usam a consulta nova. Data
regressiva e conteudo contraditorio no mesmo instante bloqueiam a gravacao.
O texto da data e conservado. Nome/IP igual ou host com diferenca de caixa nao
fundem identidades. Erros de commit ou conferencia nao confirmam a operacao.

## Ensaio isolado com rollback obrigatorio

`migrate_switch_firmware_inventory.py` oferece somente congelamento e ensaio,
sem modo de carga produtiva. Congela apenas as oito colunas do inventario em
JSON restrito, sem copiar o SQLite completo ou seus jobs. O leitor confere
o digest antes de gravar e recusa sobrescrever copia existente. O ensaio usa
a credencial SQL ja existente e aceita apenas um nome estritamente isolado
`sentinel_switch_firmware_rehearsal_<data_hora>`, usuario collector e porta 5433.

O wrapper recusa autocommit e sempre executa rollback e close, inclusive se
o corpo ou a validacao falhar. Exige autoridade vazia antes e depois, e confere
fingerprints privados das tres tabelas do espelho firmware 023/024. Nao imprime
seus valores ou hashes individuais. A inicializacao nativa e revertida; neste
ensaio nao ha escrita conjunta do espelho, integracao do scheduler ou mudanca
do leitor de producao. Essas integracoes ainda precedem uma futura ativacao.

O script PowerShell faz backup PostgreSQL em pasta com ACL restrita, congela
o inventario, confere o digest revisado e restaura o dump em banco novo sem
remover donos ou permissoes. Restringe CONNECT antes da restauracao e aplica
050 apenas nesse banco. Nao para web/escritores, cria flag, altera roles
globais ou executa jobs. Dump, copia e banco isolado permanecem preservados.

Depois de publicar, no Rigel, na mesma conta Windows da tarefa web:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_switch_firmware_inventory.ps1' `
        -ExpectedDigest '100156591ab5785441417a5afaa1957c8d0f724191b95afd400c3d89c628e298'
}
```

Esperado: `ensaio_sql_revertido`, `rollback_confirmado=true`,
`commit_executado=false`, `espelho_anterior_preservado=true` e
`espelho_gravado_nesta_etapa=false`. Se o inventario tiver mudado legitimamente
desde a auditoria, o script bloqueia o digest divergente antes de criar o banco
isolado; revisar a captura nova, sem forcar ou reutilizar um digest antigo.
