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

## Retorno do Rigel em 22/12 e preparacao da carga

O levantamento retornou cinco arquivos presentes com segunda leitura igual,
sem campos raiz desconhecidos ou marcadores sigilosos conhecidos. SharePoint
esta ausente. Auditorias tem nove campos e quatro areas; Linux tem sete campos,
ADManager seis, firewalls nove e notifications um. Os valores HTTP/TLS existentes
foram observados, nao corrigidos ou normalizados por esta migracao.

Foi preparado o repositorio **inativo**
`services/access_review_configuration_repository.py` e o schema
`054_access_review_configuration_repository.sql`. O agregado mantem as seis
fontes: arquivo ausente e `null`, objeto vazio e `{}`, e campo ausente nao e
preenchido com default. `auditorias` precisa existir. As listas preservam ordem
e duplicados aceitos; destinos e ADOMs permanecem textualmente iguais.

O schema nao e aplicado pelo import nem pela simulacao. Ele restringe a instancia
e o banco esperado, permite leitura/inicializacao/CAS ao collector e nao concede
acesso ao reader/api. O repositorio valida identidade SQL, tempos limite,
revisao monotona e releitura do estado retornado antes do commit. Falha na
conferencia da origem impede a inicializacao. Os testes desta etapa usam um
modelo transacional; concorrencia e permissoes reais ainda precisam do ensaio
isolado. Nenhum leitor ativo ou seletor de backend foi alterado.

Para simular a carga no Rigel, sem conectar ao banco:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    $py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
    & $py -B -X utf8 scripts/database/simulate_access_review_configuration.py
    if ($LASTEXITCODE -ne 0) { throw 'Simulacao nao confirmada. Envie o retorno.' }
}
```

A simulacao valida a estrutura exata, recusa campos desconhecidos, credenciais
embutidas nos enderecos e URLs com query/fragmento. Uma fonte futura com esses
campos exige revisao, nao remocao automatica de parametros. Parametros ausentes
nao sao materializados. O programa confirma duas leituras integrais e retorna
somente os resumos sanitizados e um digest limitado a presenca, nomes de campos,
areas reconhecidas, numeros/booleanos e viewport. O digest **nao inclui URLs,
ADOMs, canal do navegador ou caminho de destino** e **nao substitui comparacao
integral**: trocar um destino pode manter o mesmo digest publico. Nenhuma
configuracao, tabela, flag ou credencial e alterada.

Depois desse retorno, preparar copia congelada e ensaio SQL isolado. A ativacao
continua bloqueada ate leitores, configuracao por execucao e PAD terem seus
contratos exercitados. Nao executar o SQL 054 manualmente em producao nesta etapa.

## Ensaio isolado da carga 054

A simulacao no Rigel confirmou as cinco fontes e SharePoint ausente, com digest
publico `af9a38c35b4530469efa844d0caeebb665a5e0eaba93ad5b23d9ef07aa6bb8ea`.
Esse digest continua limitado aos parametros nao textuais: a copia e a carga
sao conferidas integralmente, inclusive enderecos e ADOMs.

`rehearse_access_review_configuration.ps1` confere a conta Windows da tarefa web,
instancia Sentinel na porta 5433 e ausencia da autoridade 054 em producao. Cria
uma pasta restrita sob `E:\Sentinel\PostgreSQL\backups`, faz backup e congela
a origem em `configuracoes-revisao-acessos.json`, sem sobrescrever copias antigas.
Depois da conferencia do resumo pelo operador, cria um banco novo com prefixo
`sentinel_access_review_config_rehearsal_`, revoga acesso PUBLIC, permite conexao
collector, restaura o backup com ACLs e aplica 054 somente nesse banco.

O Python usa a credencial SQL existente do collector. A conexao do ensaio nunca
entra no contexto psycopg que faria commit ao terminar: sempre executa rollback
e close, inclusive sob falha. A inicializacao confere o RETURNING e faz um
SELECT integral ainda dentro da transacao. Depois do rollback, confere vazio
e compara fingerprints das tabelas restauradas antes/depois. Nao exporta
payloads ou fingerprints individuais. Uma fonte congelada alterada e rejeitada
mesmo se mantiver o mesmo digest publico.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_access_review_configuration.ps1' `
        -ExpectedDigest 'af9a38c35b4530469efa844d0caeebb665a5e0eaba93ad5b23d9ef07aa6bb8ea'
}
```

As solicitacoes `Senha:` das ferramentas PostgreSQL pedem a senha SQL de
`sentinel_admin`. O script nao pede nem cadastra credenciais das ferramentas.
Nao para web/PAD/escritores, nao altera roles globais, nao remove arquivos ou
bancos, nao muda selecao de backend e nao executa revisoes/Automate. Schema e
metadados do banco isolado sao persistidos; os dados da nova autoridade sao
revertidos. Backup, copia restrita e banco isolado ficam preservados.

Em falha, enviar etapa e retorno sanitizado; nao repetir automaticamente nem
ativar em producao. Os testes locais usam modelo transacional e conferem
parsing/plano/guarda do PowerShell. A execucao nativa deste ensaio ainda precisa
do retorno do Rigel. O ensaio da carga nao encerra leitores por execucao,
concorrencia de edicoes ou uso das configuracoes pelo PAD.

## Consumidores e configuracao imutavel por execucao

O ensaio da carga no Rigel foi confirmado em
`sentinel_access_review_config_rehearsal_20261222_162523_031`: cinco fontes,
SELECT integral, rollback, autoridade vazia e 84 tabelas conferidas. Backup e
copia foram preservados em
`E:\Sentinel\PostgreSQL\backups\access-review-config-rehearsal-20261222_162523_031`.
Nao repetir a carga inicial.

O schema **055**, ainda nao aplicado em producao, acrescenta a configuracao
por execucao. A chave e o UUID da execucao normalizado somente como identificador
SQL; valores e listas das configuracoes nao sao normalizados. O primeiro pin
vence, retries releem a mesma linha e remontagens podem copiar a configuracao
da execucao original. A tabela permite somente SELECT/INSERT ao collector;
nao oferece UPDATE/DELETE. A configuracao principal continua usando CAS em 054.

`access_review_configuration_storage` exige selecao pareada valida, Rigel e
modo production. As flags novas nao sao criadas nesta etapa. Sem flags, os
leitores continuam usando o comportamento legado. Se houver selecao parcial,
invalida ou falha SQL, nao ha retorno automatico a JSON. O leitor HTTP reutiliza
o snapshot somente na requisicao atual; uma gravacao invalida essa leitura.

Foram preparados settings/diagnosticos, sino, destino SharePoint, adaptador dos
tres coletores web e preparacao da pasta de coleta. O runner fixa a configuracao
antes de conferir parametros e preserva a raiz original para conferir modelos,
credenciais e evidencias. Exports JSON por execucao sao derivados do estado SQL,
nao uma fonte alternativa. Os leitores dos coletores consultam SQL mesmo quando
existe um export antigo divergente. Export divergente nao e sobrescrito durante
retry. SharePoint ausente continua sem arquivo, e defaults so sao aplicados a
copia devolvida por `load_settings`.

### Ensaio nativo dos consumidores, sem ativacao

O script abaixo aceita somente o banco isolado anterior com 054 vazio e 055
ausente. Na versao atual aplica 055/056 somente nele, grava configuracoes sinteticas, exercita os
leitores reais sem executar coletores/renderer/PAD, altera o cadastro e confere
que retry/remontagem mantem a configuracao antiga. Testa sino desabilitado,
SharePoint ausente/configurado, JSON divergente ignorado e falha SQL sem fallback.
Na disputa nativa, duas conexoes esperam antes do INSERT, depois de terem lido
ausencia e origem: ambas precisam convergir para uma unica linha imutavel.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_access_review_configuration_consumers.ps1' `
        -Database 'sentinel_access_review_config_rehearsal_20261222_162523_031'
}
```

As solicitacoes `Senha:` sao da conta SQL `sentinel_admin`. O Python usa a
credencial collector existente. O ensaio compara as outras tabelas no inicio
e fim e mantem os dados sinteticos somente no isolado; os arquivos sinteticos
temporarios sao removidos ao terminar. Nao consulta nem altera os arquivos de
configuracao reais, DPAPI das ferramentas, tarefas ou ambiente do PAD.

Este ensaio **confirma dados sinteticos no banco isolado**, diferentemente do
ensaio anterior que reverteu a carga real. Em falha, preservar o estado e enviar
o retorno; nao repetir automaticamente. A execucao deste comando nao seleciona
SQL na aplicacao e nao exige reinicio da web.

### Pendencias antes da ativacao

O ensaio nativo dos consumidores foi concluido no banco isolado acima: cadastro
na revisao 2, tres snapshots por execucao, disputa de primeiro pin confirmada e
83 outras tabelas preservadas. Este banco agora contem dados sinteticos;
**nao repetir nele os scripts que exigem destino inicialmente vazio**.

### Levantamento das configuracoes anteriores ao corte

`audit_access_review_legacy_configuration.py` consulta somente IDs, estados e
ponteiros `collection_home` do historico SQL, em transacao somente leitura. Para
cada UUID, examina apenas os seis nomes conhecidos de configuracao nas pastas
de coleta/recuperacao. Nao le documentos, manifests, modelos, evidencias ou
cofre das ferramentas. Ponteiros fora da raiz, com travessia ou sem o UUID
correspondente nao sao seguidos; links e reparse points sao rejeitados.
Os arquivos encontrados sao validados e lidos duas vezes integralmente.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    $py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
    & $py -B -X utf8 scripts/database/audit_access_review_legacy_configuration.py
    if ($LASTEXITCODE -ne 0) { throw 'Levantamento nao confirmado. Envie o retorno.' }
}
```

O resultado contem contagens, nunca IDs, caminhos ou valores das configuracoes.
`levantamento_concluido` confirma a realizacao do levantamento, nao a aprovacao
de todas as copias: observar tambem origens nao confirmadas/alteradas, IDs
invalidos e execucoes sem configuracao identificada. Nao compara integralmente
origens concorrentes nem atribui revisao SQL a arquivos anteriores ao SQL.
Ausencia de copia nao autoriza preencher com a configuracao atual. O levantamento
nao e um snapshot atomico entre arquivos e SQL, nem pausa escritores.

Os assistentes `setup.initialize` e `rigel_test.prepare` passam a validar o SQL
quando selecionado e deixam de criar exemplos JSON das seis configuracoes.
Sem selecao SQL, seu comportamento legado permanece. Os exports por execucao
continuam derivados do snapshot SQL. Edicoes manuais de JSON nao alteram o SQL;
o adaptador `save` existente usa revisao esperada (CAS). A interface operacional
de edicao e a limpeza transacional dos snapshots ainda precisam ser fechadas.

### Preservacao das configuracoes historicas, sem ativacao

O levantamento nativo de 23/12 encontrou 16 jobs (2 completed, 14 failed), oito
execucoes, nenhum UUID invalido/duplicado e nenhum job ativo naquele momento.
Quatro UUIDs possuem as cinco configuracoes da coleta (SharePoint ausente);
12 nao possuem copia identificada. Nao foram encontradas copias de recuperacao.
Essas contagens sao um levantamento, nao uma prova de ausencia de escritores.

O schema **056** acrescenta `origem_tipo` a 055. Linhas SQL existentes ficam
com origem `sql` e revisao positiva. `legacy_copy` conserva o payload validado
e revisao SQL NULL; `legacy_missing` conserva revisao e payload NULL. As
constraints rejeitam combinacoes inconsistentes. Nao ha revisao SQL inventada
para arquivos anteriores a 054, nem defaults para configuracoes desconhecidas.
As permissoes permanecem SELECT/INSERT para o collector, sem DELETE/UPDATE.

`rehearse_access_review_configuration_history.ps1` aceita somente o isolado
anterior, com cadastro revisao 2 e tres snapshots. Aplica 056 se ausente; a versao
atual tambem aceita o schema ja aplicado pelo ensaio de consumidores. Faz uma
copia exclusiva em pasta de backup com ACL restrita a conta web, SYSTEM e
Administradores. O Python le metadados SQL e as seis configuracoes conhecidas,
confere novamente o conjunto de IDs/estados/ponteiros e todas as copias. Copias
de coleta/recuperacao divergentes, invalidas ou alteradas interrompem o ensaio;
nenhuma e escolhida ou fundida arbitrariamente. A fonte atual nao e consultada
para preencher ausencias. A copia pode conter valores operacionais e IDs:
**nao publicar seu conteudo**. O console mostra apenas contagens.

O script aplica 056 somente no isolado quando necessario. A carga historica nao permite sobrescrever
IDs existentes, compara RETURNING e SELECT integrais e executa rollback, sem
entrar no contexto psycopg que confirma transacoes. Confere fingerprints de
todas as tabelas antes/depois da transacao, ja com 056 aplicado. As tres linhas
sinteticas anteriores e o cadastro permanecem; somente o DDL fica no isolado.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_access_review_configuration_history.ps1' `
        -Database 'sentinel_access_review_config_rehearsal_20261222_162523_031'
}
```

As senhas solicitadas por psql sao de `sentinel_admin`. O Python usa a credencial
SQL collector existente. Nao reinicia web/PAD nem consulta ferramentas. A copia
e o banco isolado sao preservados; em falha, enviar somente o retorno sanitizado
e nao repetir automaticamente. As contagens podem mudar se houver novas execucoes
desde o levantamento; o script nao fixa artificialmente as quantidades 4/12.

O ensaio nativo da carga historica passou em 23/12: 16 UUIDs, quatro copias e
12 ausencias, RETURNING/SELECT integrais, rollback e 85 tabelas preservadas.
Copia restrita mantida em
`E:\Sentinel\PostgreSQL\backups\access-review-config-history-20261223_081549_374`.
O isolado anterior permanece com cadastro revisao 2, tres snapshots SQL e 056.
Nao repetir os ensaios anteriores nesse banco.

### Leitura das origens e retencao transacional

O repositorio passa a exigir 056 para leituras/pins de execucao. `legacy_copy`
devolve payload validado, origem preservada e revisao NULL, inclusive no retry
ou ao copiar para uma remontagem. `legacy_missing` devolve o erro explicito
`configuracao_historica_ausente`, sem consultar o cadastro atual, sobrescrever o
marcador ou criar um snapshot de remontagem. No runner isso ocorre antes de
alterar o historico da execucao original. JSON divergente continua sem uso.

O schema **057** cria uma funcao estreita de limpeza, SECURITY DEFINER com
search_path fixo. Recebe somente UUID hexadecimal, mantem o fence do historico
e recusa exclusao se existir job ou execucao com o UUID hexadecimal/canonico.
O collector recebe EXECUTE nessa funcao, **nao DELETE/UPDATE direto** em 055.
Pins usam locks consultivos compartilhados da origem/destino; a limpeza usa
o lock exclusivo correspondente, evitando remover a origem durante sua copia.
Colisoes do hash do lock apenas serializam UUIDs adicionais.

`cleanup_transaction` chama essa funcao, quando a configuracao SQL esta
selecionada, depois das exclusoes de job/execucao **na mesma sessao e transacao**.
Falha da funcao reverte as exclusoes SQL; falha anterior dos arquivos preserva
os registros. A exclusao de arquivos continua sem rollback. As regras existentes
de retencao manual apos 45 dias e preservacao de mensais/recentes/origem
desconhecida nao foram alteradas. Selecao parcial/invalida interrompe antes dos
arquivos, sem fallback.

O novo ensaio cria uma **nova copia do banco isolado anterior**. Aplica 057
somente nessa copia e usa dados sinteticos para conferir leitores, concorrencia,
remontagem, falhas, recusa de limpeza vinculada e exclusao atomica. Confere que
as linhas anteriores permanecem integrais e que as demais tabelas nao mudaram;
o contador do historico avanca com os fluxos sinteticos. O cadastro principal
permanece inalterado. A origem isolada, a copia restrita real e producao nao sao
alteradas. Dados sinteticos confirmados ficam somente na nova copia.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_access_review_configuration_provenance.ps1' `
        -SourceDatabase 'sentinel_access_review_config_rehearsal_20261222_162523_031'
}
```

Senhas psql/createdb: `sentinel_admin`; Python: credencial collector existente.
Nenhum job real, PAD, navegador ou ferramenta e executado. Em falha, preservar
ambos os isolados e enviar retorno sanitizado; nao repetir nem excluir bancos.
Este teste ainda nao e o corte de producao. A ativacao precisa conferir backup,
congelar/revalidar origem, inicializar 054 e importar os marcadores historicos
antes de selecionar SQL, conferir contas web/PAD e validar apos o reinicio.

O ensaio nativo de proveniencia/retencao passou em 23/12 no novo isolado
`sentinel_access_review_config_rehearsal_20261223_083515_395`: leitores,
remontagem, disputa, falhas, exclusao transacional, mensal preservada e ausencia
de DELETE direto para o collector. Linhas anteriores e 80 outras tabelas
preservadas. A origem isolada e a copia restrita anterior permanecem intactas.

### Carga conjunta e edicao por revisao esperada

`access_review_configuration_cutover` prepara um pacote com a configuracao atual,
as copias/marcadores historicos e os metadados de vinculo (IDs, estados,
collection_home, IDs de execucao e revisao da autoridade 052). Esses dados ficam
somente na copia privada; o console mostra contagens. Rele as fontes e os
metadados, rejeita jobs queued/running e exige que todos os UUIDs tenham marcador.
O conjunto nao e um snapshot atomico entre arquivos e SQL; a ativacao real ainda
precisa parar escritores numa fronteira segura.

A carga toma o fence de 052 e confirma que seus metadados coincidem com o pacote.
Exige 054/055 vazios, inicializa o cadastro e insere todos os marcadores na mesma
transacao. Compara RETURNING, SELECT integral e fonte novamente antes do commit.
Uma falha de marcador ou mudanca da fonte reverte tambem a inicializacao de 054.
Depois do commit rele o conjunto integral; em resultado incerto, conferir SQL
antes de repetir, sem apagar linhas nem voltar para JSON. A selecao pareada
somente e permitida depois dessa conferencia; escreve a flag bloqueante primeiro.

`edit_access_review_configuration.py` oferece exportacao privada, revisao da
edicao e aplicacao por CAS. Exige Rigel/production e backend SQL selecionado.
O arquivo contem version/revision/payload, com os seis nomes conhecidos e sem
defaults materializados. Exporta com abertura exclusiva, valida e rele antes
da escrita, exige revisao esperada e usa UPDATE CAS. Revisao antiga e recusada;
edicao sem mudanca nao avanca a revisao. O console mostra apenas fontes alteradas
e revisoes; snapshots de execucao continuam imutaveis.

Para uso **apos a ativacao**, a pasta de edicao deve ficar sob
`E:\Sentinel\PostgreSQL\backups\access-review-config-edit-YYYYMMDD_HHMMSS_mmm`,
com ACL protegida restrita a conta operadora, SYSTEM e Administradores. O arquivo
deve chamar `configuracoes-edicao.json`; a CLI confere pasta, owner/ACL, links,
tamanho, campos duplicados e valores. Nao usar pasta compartilhada nem publicar
o conteudo. Nao editar as copias derivadas por execucao nem o JSON antigo como
forma de alterar a autoridade SQL.

```powershell
# Depois de criar a pasta restrita e definir $arquivo para configuracoes-edicao.json:
& $py -B -X utf8 scripts/database/edit_access_review_configuration.py --export-to $arquivo
# Editar apenas payload. Usar a revisao exibida na exportacao, por exemplo 1:
& $py -B -X utf8 scripts/database/edit_access_review_configuration.py --review $arquivo --expected-revision 1
& $py -B -X utf8 scripts/database/edit_access_review_configuration.py --apply $arquivo --expected-revision 1
```

### Ensaio do corte completo, ainda sem ativar producao

O novo script cria copia privada conjunta e backup atual, restaura **outro banco
isolado novo** e aplica 054-057 somente nele. Confere metadados restaurados antes
da carga, confirma configuracao atual e marcadores historicos em uma transacao,
seleciona SQL usando apenas flags temporarias e le os settings sem JSON local.
Exercita edicao CAS, recusa revisao obsoleta e restaura os valores originais por
nova revisao (revisao final 3), sem resetar contadores nem alterar snapshots.
Confere integralmente as tabelas fora de 054/055. Nao executa jobs, PAD, navegador,
renderizacao, ferramentas ou leitura de cofre das ferramentas. A conexao SQL usa
o cofre collector existente.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_access_review_configuration_cutover.ps1'
}
```

Nao iniciar revisoes nem editar configuracoes entre a copia e o fim do ensaio;
se a fonte mudar, o script interrompe sem ativar producao. As senhas pg_dump,
createdb, pg_restore e psql sao de `sentinel_admin`. Os quatro DDLs sao enviados
em uma chamada psql; uma falha preserva o isolado parcial sem retry automatico.
O backup, o pacote privado e os dados confirmados permanecem somente na nova
pasta/banco. Nenhum isolado anterior e esvaziado ou reutilizado.

O ensaio completo passou em 23/12 no isolado
`sentinel_access_review_config_rehearsal_20261223_085841_863`: cinco fontes,
16 UUIDs (quatro copias e 12 ausencias), oito execucoes, revisao 052 igual a 1485,
carga conjunta e selecao temporaria, edicao CAS/restauracao por nova revisao,
snapshots preservados e 83 outras tabelas conferidas. Cadastro final do isolado
na revisao 3, com os mesmos valores da origem; producao nao selecionada.
Pacote e backup preservados em
`E:\Sentinel\PostgreSQL\backups\access-review-config-final-rehearsal-20261223_085841_863`.
Nao repetir o ensaio sobre esse banco nem resetar sua revisao.

### Ativacao preparada para producao

`activate_access_review_configuration.ps1` exige PowerShell elevado no Rigel,
mesma conta Windows da tarefa web e historico 052 ja selecionado em SQL.
Antes da parada, o helper confere a copia privada e o banco retido do ensaio
(cadastro revisao 3, valores, marcadores historicos, metadados e schemas).
Compara integralmente configuracoes, IDs, estados e collection_home com a fonte
atual. Somente o contador de revisao de 052 pode ter avancado sem alterar esses
dados: ele e observado de novo no corte e exigido exatamente sob o fence de
escrita. Nenhum dado de 052 e importado ou sobrescrito.

A confirmacao `ATIVAR SQL` declara que PAD, cloud e outros escritores foram
pausados pelo operador. O script nao encerra PAD nem altera seu fluxo. Faz
backup atual com integridade conferida, desabilita a tarefa web e usa a rotina
existente para parar a web. O helper exige ausencia de listener/processos web,
tarefa web desabilitada e ausencia de executores/tarefas locais conhecidos da
Revisao de Acessos. A consulta local nao prova ausencia de executor remoto/oculto;
a pausa operacional continua necessaria. Se a origem mudou, interrompe sem carga.

Congela novamente o pacote com ACL restrita, aplica 054-057 no sentinel e carrega
054/055 atomicamente com releitura integral. Nao seleciona SQL antes dessa
conferencia. Seleciona a flag bloqueante primeiro e copia somente as ACLs dos
marcadores 052 correspondentes para os novos marcadores: nao copia cofres ou
blobs DPAPI. Reabilita/inicia a web, exige HTTP 200 e confere a autoridade SQL.
Esse HTTP nao prova login, uso pelo PAD ou uma revisao completa.

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\activate_access_review_configuration.ps1' `
        -ReviewedSource 'E:\Sentinel\PostgreSQL\backups\access-review-config-final-rehearsal-20261223_085841_863\configuracoes-corte.json'
}
```

O comando pausa e reinicia a web durante o corte. A senha psql e de
`sentinel_admin`, nao a senha Windows. Os processos web/PAD continuam usando seus
cofres SQL por SID ja cadastrados. Ao final, retomar PAD/cloud somente apos
conferencia. Fontes, backup e isolados sao mantidos.

Se a falha ocorreu antes de tentar a carga e nenhuma flag foi criada, o script
pode apenas reabilitar a web com a selecao anterior; nao remove flags nem desfaz
SQL. Depois de tentar a carga, preserva o estado e nao reinicia automaticamente
para a fonte anterior. Primeiro conferir SQL e enviar o retorno sanitizado.

`-Retomar -BackupDirectory <pasta access-review-config-cutover>` exige recibo e
integridade do backup, copia congelada valida e a carga ja confirmada em SQL.
Pausa a web, confere novamente e completa somente selecao/ACLs/reinicio; nunca
reexecuta DDL ou INSERT. Destino vazio, schema parcial, origem divergente ou
carga incerta nao sao tratados como carga concluida. Nesses casos, reconciliar
explicitamente antes de outra gravacao; nao repetir o comando inicial.

Depois do sucesso, conferir leitura SQL na sessao real de
`GALAXIA\validacao.regional` (somente leitura, sem executar revisao):

```powershell
& 'C:\Automacao\.venv31410\Scripts\python.exe' -B -X utf8 `
    'C:\Automacao\scripts\database\activate_access_review_configuration.py' --check-database --require-selected
```

Conferir tambem o historico pelo navegador e uma revisao real pelo PAD com o
operador antes de declarar o dominio concluido. Nao copiar DPAPI entre contas
nem pedir recadastro das credenciais que ja funcionam. A migracao integral do
Sentinel ainda tem outros dominios pendentes; esta ativacao cobre somente as
seis configuracoes operacionais e seus snapshots.
