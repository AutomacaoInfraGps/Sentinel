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

Revisar o resumo real e preparar uma autoridade transacional para o snapshot
completo, com tratamento de coletas parciais por site e concorrencia. Integrar
as projecoes SQL existentes sem perder WLANs, RF ou dados usados pelas telas.
Antes da ativacao, cobrir antenas, Regionais, detalhe, mapa, fluxo neural e
exportacao com todos os backends ja ativos e caches antigos. Falha SQL deve
ser diagnosticada, sem transformar inventario em vazio ou voltar ao JSON.

Esta entrega cria apenas o auditor, seus testes e esta documentacao. Nenhuma
migracao de esquema, carga, flag ou reinicio de producao e necessario aqui.
