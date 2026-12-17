# UniFi: persistencia principal do snapshot completo

## Situacao atual

Ativacao produtiva concluida e conferida pelo operador em 17/12/2026: backend
PostgreSQL exclusivo, leitura primaria confirmada e HTTP 200. Publicacoes
posteriores avancaram da revisao 2 para 5, com 216 APs, 43 sites e 191 WLANs;
APs, WLANs e RF conferidos em SQL sem ler JSON. O operador confirmou as telas
apos essa conferencia. Etapa UniFi encerrada; nao repetir a carga ou o ensaio.

O ensaio conjunto no Rigel foi aprovado: 216 APs, 43 sites, 191 WLANs,
456 configuracoes e 437 estatisticas RF. As tres projecoes foram conferidas;
rollback confirmado, sem commit, com cadastro e espelhos anteriores preservados.
Digest da copia: `37359b6b8aa2fe591b128ba72e3cab5671192fdb1f5887f6bd5375a87273a28c`.
O procedimento de ensaio abaixo registra etapas anteriores; nao precisa ser repetido.

A integracao do coletor e dos consumidores esta ativa em producao. As secoes
de preparacao e ativacao abaixo registram o procedimento ja concluido. Preservar
as flags e os artefatos de backup; o JSON legado ficou fora do caminho operacional.

## Estado e fronteira

APs, radios nativos e WLANs configuradas ja possuem espelhos e leitores SQL.
Essas etapas anteriores permanecem validas. O passo atual prepara a fonte
principal de gravacao que ainda e `data/unifi.json`, compartilhada pelos tres
dominios e pelos dados de apresentacao do coletor. Nao repete suas cargas.

`UniFi.py` monta o inventario por site e chama `data_store.save_data('unifi', ...)`.
Esse salvamento acrescenta um timestamp global e escreve JSON atomicamente,
antes de publicar os espelhos de APs e WLANs. O snapshot tambem contem a
interferencia derivada por site e as listas Wi-Fi usadas pela apresentacao.
Migrar somente a projecao reduzida de APs perderia esses outros campos.

A fonte preserva o que o coletor declarou, sem comprovar a saude atual da
controladora ou de todos os equipamentos. Um site que falha pode ficar fora
da lista nova. A futura autoridade precisara preservar evidencia anterior em
falhas parciais; ausencia nao pode significar exclusao, site vazio ou AP offline.
O timestamp global de salvamento nao comprova sucesso de coleta em todos os sites.

## Conferencia conjunta somente leitura

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    $py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
    & $py -B -X utf8 scripts/database/audit_unifi_observation_source.py
    if ($LASTEXITCODE -ne 0) { throw 'Conferencia UniFi nao confirmada. Envie o retorno.' }
}
```

O auditor le somente o snapshot salvo e exige que seu conteudo continue igual
ao final da leitura. Nao importa a aplicacao/configuracao, abre banco ou cofre,
executa coletor, consulta a controladora, altera arquivo ou seleciona backend.
Mostra contagens fixas e digest global da captura valida, sem nomes, SSIDs,
MACs, IPs, modelos, comentarios ou valores de credenciais.

A conferencia cobre APs, sites, radios, WLANs configuradas e listas de
apresentacao. Preserva campos, listas, nulos, textos de datas e valores
declarados; nenhuma lista e fundida ou reordenada. A comparacao de MACs detecta
identidades equivalentes duplicadas, mas nao reescreve seus valores na origem.
Site, WLAN e AP nao recebem identidade inventada pelo nome ou IP. SSIDs iguais
em sites distintos continuam separados.

Radios usam a validacao nativa existente: recebimento da resposta e medicao
sao fatos distintos. A evidencia RF precisa corresponder ao AP e ao site
declarados; interfaces nao sao relacionadas por banda ou posicao da lista.
Valores RF ausentes/nulos/invalidos continuam distintos. Interferencia
derivada e preservada, sem recalculo ou nova validacao fisica.

WLANs configuradas mantem IDs e situacao da coleta separados das redes de
apresentacao, que podem combinar configuracao e observacoes de VAPs. Lista
configurada nao vazia exige confirmacao, identidade unica dentro do site e
horario com fuso correspondente ao catalogo declarado. O auditor nao cria
configuracao WLAN a partir de SSID ou transmissao observada.

Evidencia individual ausente em campos legados e contada como ausente; nunca
recebe a hora global para aparentar medicao nova. Um snapshot estruturalmente
valido ainda nao comprova recebimentos completos, vinculos regionais ou uma
transacao atomica entre controladora, arquivos e SQL.

Chaves JSON repetidas, numeros nao finitos, identidades duplicadas, campos
fora do esquema conhecido, tipos inesperados e contradicoes de evidencia
impedem confirmar o digest. A contagem de campos desconhecidos resume raiz,
cabecalhos de APs e sites; estruturas internas tambem sao validadas. Lista
de APs vazia exige `--allow-empty`. O arquivo tem limite de 32 MB; listas,
profundidade e quantidade de elementos tambem sao limitadas. Arquivo
redirecionado e recusado.

## Etapas seguintes

O resumo real do Rigel confirmou 216 APs (206 online e 10 offline declarados),
43 sites, 191 WLANs configuradas e 191 redes de apresentacao. Todos os APs
possuem site_id, coleta com fuso e evidencia RF: 456 configuracoes e 437
estatisticas de radio. Os 43 catalogos WLAN estao declarados confirmados.
Nao houve identidades repetidas, registros invalidos ou campos desconhecidos.
Digest: `e9f5df1364cff1a04f13d947d290f02fab57b514a5bd970766aecc3048af9ec5`.

## Repositorio inativo e ensaio isolado

`unifi_observation_repository.py` guarda o snapshot completo em uma linha
versionada, com listas e textos originais preservados. O esquema 049 concede
somente SELECT/INSERT e UPDATE dos campos necessarios ao coletor, sem DELETE
ou acesso generico para os leitores de inventario. A integracao e opt-in;
sem a configuracao completa, o fluxo produtivo continua usando sua fonte atual.

A inicializacao exige destino vazio e reconferencia da copia antes de commit.
Gravacoes seguintes usam revisao esperada, bloqueio de linha e transacao.
O repositorio exige confirmacoes e horarios com fuso para APs, sites e
catalogos WLAN, incluindo coerencia entre quantidade de APs por site e a
lista recebida. O auditor de fonte pode contar campos legados ausentes;
isso nao autoriza publicar uma captura sem essas confirmacoes no repositorio.

A politica inicial e conservadora: site conhecido ausente, WLAN sem
confirmacao, AP sem confirmacao de estado, evidencia RF perdida ou tabela RF
anteriormente presente agora indisponivel recusam a substituicao inteira.
A ultima captura SQL permanece intacta. Isso nao e uma mesclagem parcial:
tambem nao avanca os demais sites dessa publicacao recusada. Site presente
com resposta nova confirmada e lista explicitamente vazia e distinto de
site omitido. Mudanca de controladora, coleta regressiva ou conteudo
contraditorio no mesmo instante tambem impedem a escrita.

No Rigel, usando a mesma conta Windows da tarefa web:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_unifi_observation.ps1'
}
```

O script cria backup atual e copia congelada restrita, mostra a captura atual
e exige ENSAIAR antes de criar o banco isolado. O digest vivo pode mudar;
a confirmacao usa o digest da copia congelada e nao inventa que seja igual
a uma coleta anterior. Usa a senha administrativa existente para backup e
restauracao, e a credencial SQL ja existente no cofre para o ensaio.

Restaura o dump com donos e permissoes preservados em um banco novo restrito
`sentinel_unifi_observation_rehearsal_<data_hora>`. Aplica 049 apenas nele.
Inicializa a autoridade, confere o retorno e sempre executa rollback;
recusa conexao com autocommit. Depois exige autoridade vazia e compara o
cadastro e as tabelas existentes de APs, WLANs e radios com o estado anterior.
Hashes internos dessas tabelas nao sao impressos.

Sucesso: `ensaio_sql_revertido`, `rollback_confirmado=true`,
`commit_executado=false` e `cadastro_e_espelhos_anteriores_preservados=true`.
O campo `projecoes_normalizadas_gravadas_nesta_etapa=false` delimita a prova:
este ensaio testa o snapshot completo e preservacao dos espelhos, ainda nao
sua escrita conjunta. Nenhuma carga antiga de APs/WLANs/RF e repetida.

Dump, copia e banco isolado ficam preservados. A pasta restrita e
`E:\Sentinel\PostgreSQL\backups\unifi-observation-rehearsal-<data_hora>`.
Web e escritores continuam funcionando, sem consultar a controladora,
alterar arquivos de origem, selecionar backend ou aplicar 049 em producao.
A ativacao produtiva descrita ao final usa um modo explicito separado deste ensaio.

## Integracao seguinte

O primeiro ensaio completo no Rigel foi aprovado e revertido, com 216 APs,
43 sites, 191 WLANs, 456 configuracoes RF e 437 estatisticas RF. Cadastro e
espelhos anteriores permaneceram intactos. Artefatos preservados:

- Banco: `sentinel_unifi_observation_rehearsal_20261217_072645_074`.
- Pasta: `E:\Sentinel\PostgreSQL\backups\unifi-observation-rehearsal-20261217_072645_074`.
- Digest: `37359b6b8aa2fe591b128ba72e3cab5671192fdb1f5887f6bd5375a87273a28c`.

### Transacao conjunta de APs, WLANs e radios

Agora o repositorio grava o snapshot e suas tres projecoes na mesma conexao,
sem criar arquivos de publicacao. Usa o cadastro regional SQL lido e bloqueado
na mesma transacao, sem consultar o cadastro JSON aposentado ou o cofre de
equipamentos. Os escritores existentes ganham funcoes internas que usam o
cursor do chamador, sem abrir conexao, redefinir isolamento ou executar commit.
Seus pontos de entrada legados continuam disponiveis enquanto a autoridade
principal ainda nao foi inicializada; depois passam a recusar publicacoes.

A projecao de APs atualiza sites antes da projecao WLAN e da evidencia RF.
Depois, sao relidos sites, APs, WLANs, seus marcadores e as tabelas RF, conferindo
valores e horarios. Uma linha mais nova no espelho nao pode ser apenas pulada
e confirmar um snapshot anterior: a divergencia cancela a transacao inteira.
Falha em qualquer dominio, no callback de origem ou no commit preserva tudo.
Os instantes normalizados continuam em UTC; o snapshot completo conserva os
textos originais. Os hashes dos artefatos montados em memoria nao afirmam
representar os bytes do arquivo vivo.

O primeiro marcador RF pode ser inicializado junto da autoridade usando uma
captura nova compativel, sem repetir a carga historica de RF. A fonte inicial
imutavel continua preservada. Contexto, publicacao ou recebimento regressivos
e evidencia contraditoria no mesmo recebimento continuam bloqueados. Linhas
historicas dos espelhos nao sao convertidas em offline pela ausencia.

Com a nova versao publicada, reutilize a copia e o banco isolado existentes:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    $py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
    & $py -B -X utf8 scripts/database/migrate_unifi_observation.py `
        --source 'E:\Sentinel\PostgreSQL\backups\unifi-observation-rehearsal-20261217_072645_074\observacoes-unifi.json' `
        --rehearse-db sentinel_unifi_observation_rehearsal_20261217_072645_074 `
        --expected-digest 37359b6b8aa2fe591b128ba72e3cab5671192fdb1f5887f6bd5375a87273a28c
    if ($LASTEXITCODE -ne 0) { throw 'Ensaio conjunto UniFi nao confirmado. Envie o retorno.' }
}
```

Nao repete backup ou restauracao e usa a credencial SQL ja existente. Exige
autoridade vazia antes e depois do rollback. A prova aprovada acrescenta
`projecoes_normalizadas_conferidas=true` e `catalogo_regional_acessado=true`,
com `rollback_confirmado=true`, `commit_executado=false` e os espelhos anteriores
novamente iguais ao estado inicial.

### Coletor e consumidores preparados

`Unifi.Py` captura a revisao antes da primeira requisicao HTTP. A publicacao
usa esse token uma unica vez e exige a mesma revisao SQL; conflito ou coleta
incompleta preservam a captura anterior inteira. `data_store` publica pelo
repositorio sem gravar JSON nem acionar os publicadores paralelos no modo SQL.
A copia antiga `scripts/Unifi.py`, que nao produz o catalogo WLAN completo,
e bloqueada antes de consultar a controladora quando esse modo esta ativo.

A selecao exige os dois arquivos locais exatos, na conta e ambiente produtivos
do Rigel: `instance/unifi-observation-storage.json` com backend `postgresql`
e `instance/unifi-observation-sql-only.json` com version inteiro 1. Configuracao
parcial ou invalida gera erro; nao autoriza fallback. Esses arquivos ainda nao
sao criados por esta entrega.

Antenas, Regionais, detalhe, estado operacional, mapa, fluxo neural,
exportacao e consolidado usam o snapshot principal por essa fronteira.
Snapshot, endpoint e vinculos SQL de sites sao lidos na mesma transacao curta,
em lote. O contexto Flask reutiliza a captura, sem consulta por AP. Os leitores
paralelos de APs, WLANs e RF nao iniciam seus workers nesse modo.

O mapa substitui o inventario antigo de APs pelo inventario SQL atual antes
da filtragem final de permissoes. MAC, site e vinculo regional identificam o AP;
nome parecido ou IP compartilhado nao criam associacao. Manutencao independente
so e preservada para a mesma identidade, site, regional e IP. Dados nao
autorizados nao sao reinseridos no payload da tela de antenas.

Escritores primarios e os seis pontos de escrita legados de APs/WLANs/RF
compartilham advisory lock transacional antes dos locks de tabelas. Quando a
autoridade 049 existe, esses publicadores antigos recusam a escrita. A protecao
depende de processos com codigo atualizado; a ativacao ainda precisa pausar
todos os escritores anteriores.

Testes executam o coletor real com transporte simulado, `data_store`, os
escritores legados, o template real de Regionais e os caminhos de mapa/fluxo/
XLSX com UniFi, switches e VPNs SQL selecionados juntos e cache antigo.
Falhas primarias propagam erro tipado, incluindo os cards de Regionais e as
validacoes WLAN/RF, em vez de inventario vazio. O consolidado tambem recusa
fallback HTML quando a leitura primaria falha. Isso nao substitui a conferencia
produtiva do navegador e de uma coleta apos a futura ativacao.

## Ativacao controlada e retomada

`activate_unifi_observation.ps1` exige Rigel produtivo, PowerShell elevado na
mesma conta Windows da tarefa web, ensaio ja aprovado e outros escritores
pausados. Confere a copia do ensaio pelo digest revisado, valida a instancia
Sentinel da porta 5433 e cria backup novo em pasta com ACL restrita. Nao repete
restauracao nem altera o PostgreSQL do Aegis.

Depois desabilita a tarefa web, para e confirma ausencia do listener, preserva
o JSON original e congela a captura atual. A captura atual pode diferir do
ensaio; suas contagens e digest sao mostrados antes da confirmacao da carga.
Aplica apenas 049, exige autoridade vazia, fonte estavel, web parada e a conta
confirmada, e inicializa snapshot, APs, WLANs e RF na mesma transacao.

Antes de selecionar o backend, relê a autoridade e todas as projecoes em uma
transacao REPEATABLE READ READ ONLY. Usa o horario do marcador RF efetivamente
gravado para reconstruir a comparacao; nao inventa uma captura com a hora da
auditoria. A consulta regional nao usa FOR SHARE nem provoca escrita. Exige
revisao 1 e igualdade integral com a captura congelada antes de criar as flags.
Confirma a leitura primaria com os vinculos SQL, inicia a web, espera HTTP 200
e repete a conferencia SQL. Isso ainda nao comprova o uso no navegador ou uma
coleta real posterior.

Com esta entrega publicada, no Rigel:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\activate_unifi_observation.ps1' `
        -ExpectedDigest '37359b6b8aa2fe591b128ba72e3cab5671192fdb1f5887f6bd5375a87273a28c' `
        -EnsaioDirectory 'E:\Sentinel\PostgreSQL\backups\unifi-observation-rehearsal-20261217_072645_074'
}
```

O JSON permanece como copia legada, fora da leitura/escrita operacional apos
a selecao SQL. Nao existe retorno automatico ao JSON. Nenhuma carga anterior
de APs, WLANs ou RF e repetida como carga historica; os espelhos sao conferidos
e atualizados pela transacao conjunta da nova autoridade.

Se interromper, envie a etapa e o retorno sanitizado. Preserve a pasta nova
`unifi-observation-cutover-<data_hora>`. A retomada explicita usa `-Retomar`,
o mesmo `-ExpectedDigest` e `-BackupDirectory` com essa pasta. Confere contexto,
hash da copia, fonte atual e SQL antes de qualquer inicializacao; autoridade
ja presente nao e carregada de novo. Na retomada inicial, revisao posterior
a 1 ou conteudo divergente bloqueia a selecao ainda incompleta. Flags parciais podem ser completadas
somente depois da conferencia; flags divergentes nao sao sobrescritas.

Antes de tentativa de carga, uma falha permite solicitar reinicio do backend
anterior. A partir da tentativa de commit, o script nao reinicia escritores
legados nem afirma que houve rollback: mantem o estado para conferencia. Se
SQL ja foi selecionado, preserva essa selecao mesmo se o healthcheck falhar.
O novo dump tem o catalogo conferido; restauracao desse dump novo nao e afirmada.

Conferencia posterior, sem JSON, gravacao ou coleta:

```powershell
$py = Join-Path 'C:\Automacao' '.venv31410\Scripts\python.exe'
& $py -B -X utf8 'C:\Automacao\scripts\database\migrate_unifi_observation.py' --check-database
```

### Retomada do corte de 17/12/2026

A carga produtiva foi confirmada na revisao 1 com digest
`266b2f01c47ce2cb5bfd9f4de586a7bf6def2231030f49ec6b46c57f9a34559a`.
APs, WLANs e RF conferiram integralmente com a captura congelada. O corte
parou em `selecao_backend`, com as flags ja selecionadas e web ainda parada.
Pasta: `E:\Sentinel\PostgreSQL\backups\unifi-observation-cutover-20261217_082244_995`.

O diagnostico somente leitura confirmou endpoint, 43 IDs de sites e um nome
com espacos externos no snapshot nativo. A projecao SQL ja usa `_text` do
escritor para retirar esses espacos. A leitura passa a aplicar exatamente essa
regra ao nome esperado, sem alterar snapshot, revisao, SQL ou vinculos por ID.
Nomes realmente diferentes e IDs ausentes continuam bloqueando a leitura.

Publicar a correcao e retomar com `-Retomar`, a pasta acima e o digest do ensaio
`37359b6b8aa2fe591b128ba72e3cab5671192fdb1f5887f6bd5375a87273a28c`.
Esse parametro identifica o ensaio aprovado; o digest da carga atual e
reconferido pelo contexto preservado. Nao executar novamente uma ativacao nova.

Uma publicacao posterior avancou a autoridade para revisao 2, com o snapshot
e as tres projecoes SQL conferidos. Quando a retomada encontra ambas as flags
exatas ja selecionadas, autoridade inicializada e revisao maior que 1, confere
o estado SQL atual novamente em vez de compara-lo com a captura inicial antiga.
Exige projecoes validas e revisao nao regressiva. Continua conferindo contexto,
backup e copia congelada do corte; nao executa carga nem substitui o estado novo.
Flags ausentes, parciais ou divergentes nao autorizam essa excecao. A leitura
primaria ainda e confirmada antes do reinicio da web.
