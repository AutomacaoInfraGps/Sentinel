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
