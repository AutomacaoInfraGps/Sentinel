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

O modo de ensaio de `migrate_switch_firmware_inventory.py` oferece congelamento
e rollback isolado, separado da carga produtiva explicita. Congela apenas as oito colunas do inventario em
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

## Integracao preparada e ativacao

O ensaio real foi aprovado e revertido: 140 registros, mesma assinatura da
fonte, autoridade vazia apos rollback e espelho anterior intacto. Artefatos:

- Banco `sentinel_switch_firmware_rehearsal_20261217_085837_394`.
- Pasta `E:\Sentinel\PostgreSQL\backups\switch-firmware-rehearsal-20261217_085837_394`.

As integracoes seguintes estao implementadas, mas ainda dependem de selecionar
explicitamente o backend. `record_firmware_identity`, `get_firmware_identity`
e `list_firmware_inventory` do scheduler usam o repositorio nativo nesse modo.
Mantem limpeza/limites das entradas do produtor, modelo mais longo, campos
de apresentacao em Brasilia e ordenacao textual decrescente ja usada na lista.
As demais operacoes do scheduler continuam usando SQLite. Nao retirar esse
arquivo, nem migrar ou executar jobs para validar o inventario.

A selecao exige `instance/switch-firmware-inventory-storage.json` exatamente
com backend postgresql e `instance/switch-firmware-inventory-sql-only.json`
com version inteiro 1, no Rigel produtivo. Arquivos parciais/invalidos geram
erro. Leitura ou escrita SQL falha nao volta ao inventario SQLite. O helper
das telas confere os oito campos dos registros ja selecionados pelo chamador,
sem substituir a lista por dados fora do escopo. A captura SQL e reutilizada
no contexto Flask; uma escrita invalida o cache local desse contexto.

No modo primario, o worker do espelho e seu leitor opcional nao sao iniciados.
Os publicadores legados de carga/sync 023/024 usam o mesmo advisory lock da
autoridade antes de locks de tabela e recusam escrita depois da inicializacao
050. As tabelas antigas permanecem preservadas como espelho historico; nao
sao uma segunda autoridade atualizada em paralelo nessa nova etapa. O status
antigo do worker nao comprova prontidao do novo backend. A consolidacao final
de auditorias precisa respeitar essa diferenca.

`activate_switch_firmware_inventory.ps1` reutiliza o ensaio aprovado e cria
backup PostgreSQL novo com ACL restrita. Para a web, congela somente o inventario
nativo (nao copia o arquivo SQLite inteiro), aplica 050 em producao, exige
destino vazio e inicializa a autoridade em uma transacao. Confere SQL contra
a copia e reconfirma os dados atuais do inventario SQLite antes das flags.
Depois confirma a leitura primaria, reinicia a tarefa web, espera HTTP 200
e confere SQL novamente sem reler o SQLite. Nao afirma restauracao testada
do dump novo apenas por ter lido seu catalogo.

Exige PowerShell elevado na conta da tarefa web e outros escritores pausados.
A parada da web exige tambem que nenhuma atualizacao de firmware esteja
marcada como running no SQLite. O preflight abre readonly com authorizer e
consulta apenas a coluna status de scheduled_updates, sem credenciais,
payloads, historico ou qualquer alteracao de job. Um running ou erro de
conferencia bloqueia antes de desabilitar/parar a web. Essa consulta de status
e exclusiva do corte; o auditor de fonte e a conferencia SQL nao leem jobs.
A retomada `-Retomar -BackupDirectory <pasta-do-corte>` confere os artefatos
e a autoridade existente antes de considerar qualquer carga. Com ambas as
flags exatas ja selecionadas e revisao posterior, confere a autoridade atual
em vez de exigir igualdade com a captura inicial antiga. Flags parciais ou
divergentes nao autorizam essa excecao. Nao repete carga, nao sobrescreve flags
divergentes e nao reinicia escritores antigos depois de uma tentativa incerta
de commit. Mantem o backend selecionado se houver falha posterior.

Depois de publicar, no Rigel:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\activate_switch_firmware_inventory.ps1' `
        -ExpectedDigest '100156591ab5785441417a5afaa1957c8d0f724191b95afd400c3d89c628e298' `
        -EnsaioDirectory 'E:\Sentinel\PostgreSQL\backups\switch-firmware-rehearsal-20261217_085837_394'
}
```

O parametro identifica a copia do ensaio; o inventario atual e mostrado e
confirmado separadamente antes da carga, podendo ter avancado legitimamente.
As copias e o SQLite de jobs permanecem preservados. Nao repetir 023/024 ou
o ensaio para executar esse corte. Depois conferir a tela e uma consulta real
de firmware autorizada, sem executar atualizacao do equipamento. Conferencia
posterior somente SQL, sem equipamento, jobs, SQLite ou cache JSON:

```powershell
$py = Join-Path 'C:\Automacao' '.venv31410\Scripts\python.exe'
& $py -B -X utf8 'C:\Automacao\scripts\database\migrate_switch_firmware_inventory.py' --check-database
```
