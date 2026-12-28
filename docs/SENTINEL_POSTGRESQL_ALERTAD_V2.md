# Migracao Alerta AD V2

V1 foi ativado em PostgreSQL exclusivo no Rigel em 28/12/2026. Este pacote nao
repete sua carga nem altera seu worker. V2 ainda opera nas fontes anteriores.

## Fronteira do V2

| Banco atual | Schema/app | Tabelas | Colunas originais |
| --- | --- | --- | --- |
| capture | 3 / 0x41445632 | 6 | 33 |
| effects integrado | 2 / 0x41444532 | 12 | 53 |
| directory integrado | 2 / 0x41445432 | 9 | 39 |
| commands | 1 / 0x41444332 | 2 | 10 |

Sao 29 tabelas e 135 colunas. Captura/ack de trabalho, efeitos idempotentes,
diretorio e mailbox formam uma fronteira; nao cortar um banco isoladamente.
Escopo/configuracao, health/publicacao, locks e leitores tambem precisam ir para
o caminho SQL. Tabelas vazias nao dispensam seus futuros escritores da migracao.
Outro candidato core/schema 1 nao deve ser confundido com o integrado configurado.

O contrato services/alertad_v2_schema.py e o DDL 063 sao reproduzidos por
tools/manual/build_alertad_v2_model.py a partir de quatro bancos sinteticos novos.
So a geracao local importa construtores de stores; o auditor nativo importa o
contrato estatico, sem inicializar worker, construtor SQLite ou aplicacao web.

## Conferencia e modelo isolado

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_alertad_v2_model.ps1'
}
```

Executar na conta Windows da web. Usar a senha SQL sentinel_admin nos prompts.
O primeiro retorno confere somente os quatro caminhos do root V2 configurado
no console. Cada banco e aberto URI mode=ro/query_only/trusted_schema=OFF, com
authorizer e orcamento de dois segundos, sem immutable=1. Compara app/version,
colunas/defaults/PK/FK, SQL de tabelas e indices; recusa tabelas/views/triggers ou
indices inesperados em vez de descarta-los. Nao consulta payloads de historico,
nao executa COUNT de milhoes de registros e nao recalcula filas. Le apenas schema,
sqlite_sequence e os dois contadores declarados de recent/recovery. Arquivos nao
podem ser UNC, reparse, hard links ou exceder o limite ja adotado de 16 GiB/banco.
SQLite ainda pode fazer bookkeeping de leitura; nenhum DML da origem e autorizado.

O relatorio informa tamanhos e espaco livre para dimensionar a futura transferencia.
Le health.json limitado, exportando somente indicadores de status/recencia; isso
nao prova saude end-to-end. Acoes e comandos de processos passam por memoria/stdin,
sem execucao/exportacao. Compara runner/wrapper com a copia do repositorio e perfil
integrated/core com o root configurado. Perfis ambiguos/dinamicos e codigo divergente
ficam desconhecidos. Conta da tarefa e comparada por SID, mas nao se presume a
associacao tarefa/processo nem o ambiente ou todos os modulos efetivamente carregados.
Nao sao exportados contas, caminhos operacionais, comandos, payloads ou bookmarks.

Se a origem passar, o wrapper cria um banco template0 novo com prefixo
sentinel_alertad_v2_model_<data_hora>, somente no PostgreSQL Sentinel/5433 e
E:/Sentinel/PostgreSQL/data. Aplica 063 exclusivamente nele. O DDL recusa sentinel
e qualquer outro banco, e o transporte exige identidade sentinel_collector e
esse mesmo prefixo. Nenhuma selecao de backend ou pausa de tarefas ocorre.

O ensaio usa somente quatro fontes sinteticas temporarias, com UTF-8, tabs,
quebras de linha, literal \\N, nulos, rowids com lacunas e highwater de
autoincrement maior que o ultimo ingress_id. Confere COPY FROM e releitura COPY
TO de todas as celulas, reverte e exige todos os objetos de dados vazios.
Nao le nem congela os milhoes de payloads ativos do V2. Preservar o isolado ao
terminar ou falhar; nao repetir automaticamente.

## Transporte e semantica

Usa COPY por linha em transacao, com codecs int8/text explicitos na releitura;
nao usa fetchall/fetchmany sobre tabelas de payload nem forma um JSON/lista de
todo o historico. O buffer Python fica limitado a linhas com no maximo 4 MiB/celula
e 8 MiB/linha. Valores fora do contrato sao recusados, nunca truncados/coagidos.
O mecanismo segue a API documentada de
[COPY do psycopg](https://www.psycopg.org/psycopg3/docs/basic/copy.html).
A comparacao e integral, sem substituir dados por um hash.

source_order preserva cada rowid original; source_control/table_control guardam
versoes e highwaters. INTEGER vira bigint, textos permanecem text COLLATE C,
JSON/datas/tokens nao sao parseados ou reserializados pelo transporte. Mantem
CHECK, UNIQUE, FK e indices conhecidos. SQLite permite varios NULL em PK TEXT
nao declarada NOT NULL; o modelo usa UNIQUE nessas colunas e PK source_order,
preservando essa semantica em vez de rejeitar ou fundir essas linhas. INTEGER
PRIMARY KEY alias de rowid continua nao nulo e igual a source_order. Nenhuma
identity/sequence PostgreSQL e inicializada com max(id) ignorando sqlite_sequence.

O transporte atual e deliberadamente permitido apenas no isolado. A futura carga
real precisa de copias congeladas privadas com todos os escritores V2/web pausados,
comparacao integral e capacidade de disco/WAL conferida. Quatro snapshots abertos
separadamente na origem ativa nao sao um snapshot atomico entre bancos. Nao limpar
recovery, reenfileirar efeitos ou reconstruir payloads ja expurgados para facilitar
a migracao. outbox internal/pending nao significa mensagem externa pendente.

## Restante desta frente

Adaptar stores/transactions e leituras diretas, captura/efeitos/retencao,
diretorio/mailbox, estado de health/publicacao e escopo; conferir concorrencia,
recovery e reinicio. Depois, copia fresca/backup, carga e releitura integral,
selecao vinculada ao root efetivo, corte e aceite de UI/jobs. V1 continua SQL e
V2 continua funcional durante esses passos. Este modelo nao e ativacao de V2.
