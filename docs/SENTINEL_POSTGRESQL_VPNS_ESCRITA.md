# Observacoes de VPNs: preparacao da persistencia primaria

## Fronteira atual

O coletor ativo consulta VPNs pelo FortiManager. `operational_state.py` ainda
publica o grupo `groups.vpns` em `output/sentinel_operational_state.json`, que
tambem contem outros dominios. As tabelas de VPNs e seus leitores opcionais
existentes sao espelhos; a existencia deles nao confirma persistencia primaria.
Nao retirar o arquivo compartilhado inteiro nem repetir as cargas antigas.

Esta etapa prepara apenas a conferencia da fonte. Nao cria esquema, flags,
agendamentos ou credenciais, e nao altera publicacao, filtros ou telas.

## Conferencia do grupo nativo

```powershell
Set-Location 'C:\Automacao'
$py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
& $py -B -X utf8 scripts/database/audit_vpn_observation_source.py
```

O comando le o arquivo salvo, seleciona somente o grupo `vpns` e mostra
contagens, categorias fixas e digest global desse grupo. Preserva todos os
campos conhecidos, comentarios, ordem da lista, valores nulos e ausencias.
Nao inclui conteudo dos demais grupos no digest. Le novamente e exige que o
grupo VPN permaneca igual; mudancas apenas em outros grupos nao invalidam a
conferencia. Isso nao estabelece snapshot atomico com outras fontes ou SQL.

O namespace FortiManager e opaco, nao um serial inferido. A identidade e
`device_namespace + device + vdom + tunel`; nomes iguais em dispositivos ou
VDOMs diferentes permanecem registros distintos. Duplicidade dessa identidade
bloqueia o digest. Nao funde identidades, infere vinculos regionais nem abre o
cadastro JSON aposentado ou o cadastro SQL.

`coletado_em` precisa ser completo, com fuso e nao futuro. A hora legada de
`ultima_verificacao` e classificada separadamente e nao recebe data inventada.
Publicacao/alteracao podem conservar datas declaradas sem fuso; nao sao prova
de medicao nova. O auditor nao converte texto de data ou status.

O grupo publicado pelo mapa tambem preserva `ip`, `descricao` e
`ultima_atualizacao_mapa`. Sao campos de apresentacao/alteracao; IP vazio
continua vazio e o horario do mapa nunca substitui `coletado_em`. A primeira
leitura do Rigel trouxe 173 registros, 172 vinculados por rotulo e um sem
rotulo regional. Foram 517 ocorrencias de campos ainda nao reconhecidos pelo
auditor. Um teste com o bloco real de montagem de VPNs, a funcao real de
timestamps e o publicador real (escrita simulada) reproduziu 172 campos `ip`,
173 `descricao` e 172 `ultima_atualizacao_mapa`. O reconhecimento desses
campos nao descarta dados, altera vinculos ou autoriza a carga.

A validacao aceita a origem FortiManager declarada pelo coletor atual. Fonte
SSH, origem ambigua, campo desconhecido, tipo inesperado, chave JSON duplicada,
numero nao finito ou identidade incompleta impedem confirmar digest. A saida
nao imprime nomes de campos desconhecidos que possam conter dados da origem,
nem nomes de dispositivos, tuneis, IPs, comentarios ou segredos. Lista vazia
exige `--allow-empty`, sem inventar registros ou interpretar ausencia como falha.

Limites: arquivo de ate 32 MB, ate 10 mil registros, textos limitados e recusa
de arquivo redirecionado. Nenhuma falha e tratada como conjunto vazio valido.
Esse comando nao importa o aplicativo, abre cofre, acessa banco, executa
coletor, contata equipamento, grava arquivo ou seleciona backend.

## Proxima preparacao

O resultado real vai definir a carga do grupo atual, mantendo os outros grupos
intactos e preservando diferencas entre VPNs observadas, vinculos regionais e
dados derivados do mapa. A integracao precisa cobrir as fontes efetivas da
tela de VPNs, cards, detalhe regional e mapa com o backend SQL ativo, alem de
concorrencia e falha de coleta. Healthcheck sozinho nao comprova essas telas.
