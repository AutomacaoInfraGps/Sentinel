# UniFi: persistencia principal do snapshot completo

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
ou acesso generico para os leitores de inventario. O codigo ainda nao e
usado pelo coletor ou pelas telas.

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
Nao existe modo de carga produtiva neste migrador.

## Integracao seguinte

Integrar as projecoes SQL existentes na transacao do snapshot completo,
sem perder WLANs, RF ou dados usados pelas telas.
Antes da ativacao, cobrir antenas, Regionais, detalhe, mapa, fluxo neural e
exportacao com todos os backends ja ativos e caches antigos. Falha SQL deve
ser diagnosticada, sem transformar inventario em vazio ou voltar ao JSON.
