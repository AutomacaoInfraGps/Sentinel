# Observacoes de VPNs: preparacao da persistencia primaria

## Fronteira atual

O coletor ativo consulta VPNs pelo FortiManager. `operational_state.py` ainda
publica o grupo `groups.vpns` em `output/sentinel_operational_state.json`, que
tambem contem outros dominios. As tabelas de VPNs e seus leitores opcionais
existentes sao espelhos; a existencia deles nao confirma persistencia primaria.
Nao retirar o arquivo compartilhado inteiro nem repetir as cargas antigas.

O auditor confere a fonte sem banco. O repositorio e o ensaio abaixo preparam
a autoridade SQL ainda inativa. Nao selecionam backend, criam credenciais ou
alteram a publicacao, filtros ou telas.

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

## Repositorio inativo e ensaio isolado

A simulacao real no Rigel confirmou 173 registros validos, nenhum campo
desconhecido ou identidade repetida e um registro sem rotulo regional. O digest
daquela captura foi `b8f56fd1e80a7d0481ca1ef1903dc54f3b50cb4736c18a23c506c1a22b6f9e3c`.
Ele identifica aquela versao, nao uma coleta futura do arquivo vivo.

`vpn_observation_repository.py` guarda o grupo completo em uma linha versionada.
A inicializacao exige destino vazio e reconferencia da origem antes do commit.
Alteracoes usam revisao esperada, bloqueio de linha e transacao; revisao antiga,
coleta regressiva ou status/interface contraditorios na mesma coleta falham.
Remover tunel exige coleta mais nova no mesmo contexto declarado. Esvaziar um
contexto exige comprovacao adicional e esta bloqueado nesta etapa. Nenhuma
dessas verificacoes comprova a saude real dos tuneis ou vinculos regionais.

O esquema 048 concede ao coletor somente SELECT, INSERT e UPDATE dos campos
necessarios. O ensaio aplica esse esquema apenas ao novo banco isolado.
O codigo ainda nao e usado pelos publicadores ou leitores operacionais.

Execute no Rigel, na mesma conta Windows da tarefa web:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_vpn_observation.ps1'
}
```

O script valida instancia, conta da tarefa e pastas; cria backup restrito,
congela somente `groups.vpns`, mostra contagens e pede ENSAIAR para o digest
atual. Mudancas em outros grupos nao entram na copia. Usa a senha administrativa
existente para backup/restauracao e a credencial SQL do cofre para o ensaio.
Nao pede credenciais de equipamentos.

Restaura o backup preservando donos e permissoes em
`sentinel_vpn_observation_rehearsal_<data_hora>`, com acesso PUBLIC revogado.
A carga desse grupo e sempre revertida, mesmo em falha; conexao com autocommit
e recusada. Depois exige autoridade vazia e compara o cadastro e as tabelas
anteriores de VPNs. O resultado aprovado e `ensaio_sql_revertido`,
`rollback_confirmado=true` e `commit_executado=false`.

O banco isolado, dump e copia restrita permanecem em
`E:\Sentinel\PostgreSQL\backups\vpn-observation-rehearsal-<data_hora>` para
conferencia. Web e escritores continuam funcionando. O script nao escreve no
arquivo compartilhado, nao executa coletor e nao consulta equipamentos.
A carga produtiva e exclusiva do modo explicito `--apply`, com digest exato,
escritores pausados e conta de execucao confirmada. O modo de ensaio continua
restrito ao banco isolado e sempre reverte sua transacao. Nenhum modo do
migrador cria flags ou reinicia a web.

### Ensaio inicial aprovado e transacao conjunta

O ensaio inicial no Rigel aprovou a carga do grupo completo com rollback, sem
gravar o espelho normalizado. Foram preservados o cadastro e as tabelas de VPNs:

- Banco: `sentinel_vpn_observation_rehearsal_20261216_151345_694`.
- Pasta: `E:\Sentinel\PostgreSQL\backups\vpn-observation-rehearsal-20261216_151345_694`.
- Digest: `b8f56fd1e80a7d0481ca1ef1903dc54f3b50cb4736c18a23c506c1a22b6f9e3c`.

Agora o repositorio prepara a projecao usando a estrutura regional SQL lida
e bloqueada na mesma transacao. A inicializacao e as alteracoes gravam grupo,
linhas de VPN e marcador juntos. A projecao e relida antes de retornar. Uma
falha na projecao, na conferencia da origem ou no commit cancela tudo. O grupo
original preserva comentarios, ordem, campos do mapa e textos de datas. A
projecao normalizada conserva sua conversao de instantes com fuso para UTC;
seus hashes representam envelopes em memoria do grupo e cadastro SQL, sem
afirmar leitura dos arquivos JSON antigos.

A inicializacao pode avancar um espelho existente e compativel sem exigir
repetir a captura historica inicial. Continua bloqueando contexto diferente,
coleta regressiva, evidencia contraditoria no mesmo instante ou destino
regional divergente. A fonte historica e as tabelas SSH nao sao regravadas.
Tuneis retirados de coleta nova permanecem historicos, sem serem forcados offline.

Cargas iniciais e sincronizacoes legadas usam o mesmo bloqueio transacional
antes dos bloqueios das tabelas. Depois que a autoridade existir, esses
escritores sao recusados. A funcao que grava a projecao dentro da transacao
nao abre conexao, altera isolamento, resolve credencial ou executa commit.

Para conferir a transacao conjunta, reutilize o banco isolado e a copia ja
aprovados. Nao e necessario repetir backup/restauracao ou digitar senhas
administrativas. Com a versao nova publicada e atualizada no Rigel:

```powershell
Set-Location 'C:\Automacao'
$py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
& $py -B -X utf8 scripts/database/migrate_vpn_observation.py `
    --source 'E:\Sentinel\PostgreSQL\backups\vpn-observation-rehearsal-20261216_151345_694\observacoes-vpns.json' `
    --rehearse-db sentinel_vpn_observation_rehearsal_20261216_151345_694 `
    --expected-digest b8f56fd1e80a7d0481ca1ef1903dc54f3b50cb4736c18a23c506c1a22b6f9e3c
```

Exige autoridade ainda vazia e credencial SQL existente. O resultado aprovado
acrescenta `projecao_normalizada_conferida=true`, mantendo rollback confirmado,
commit falso e cadastro/espelho anteriores preservados depois do rollback.
Producao e telas continuam no backend atual.

## Integracao seguinte

O segundo ensaio no mesmo banco isolado foi aprovado no Rigel, com 173 registros,
`projecao_normalizada_conferida=true`, rollback confirmado e commit falso.
Cadastro, espelho anterior e arquivo compartilhado foram preservados.

`vpn_observation_storage.py` prepara a selecao explicita do backend. Sem os
dois arquivos abaixo, nenhum backend e ativado por esta entrega:

- `instance/vpn-observation-storage.json`: `{"backend":"postgresql"}`.
- `instance/vpn-observation-sql-only.json`: `{"version":1}`.

Arquivo parcial, duplicado, malformado, conta/ambiente divergente ou caminho
alternativo com modo SQL ativo causam erro, sem recorrer a VPNs locais.
Nao crie esses arquivos manualmente antes do procedimento de corte.

A integracao preparada contempla leitura da tela VPN, cards de Regionais,
detalhe regional, notificacoes, API operacional, mapa, fluxo neural e exportacao.
Um snapshot SQL por requisicao fornece o grupo atual, sem selecionar registros
por IDs antigos do arquivo compartilhado. As associacoes declaradas na leitura
nao sao refeitas por nomes, comentarios ou aliases. O processo atual de
resolucao continua na coleta explicita, antes da gravacao transacional.

A tela VPN em modo SQL nao executa coleta ao abrir, inclusive para grupo vazio.
Coleta indisponivel preserva a ultima evidencia; revisao antiga, conflito SQL ou
erro de leitura nao confirmam sucesso nem renderizam zero regionais como se
o cadastro estivesse vazio. A resposta conserva datas de coleta declaradas;
o acesso a uma pagina nao torna uma coleta antiga recente.

O publicador manual le a revisao antes de consultar o FortiManager. Ao final,
exige a mesma revisao, revalida o backend e consome o contexto uma unica vez.
Uma coleta concorrente nao e sobrescrita nem repetida automaticamente.
O mapa usa esse caminho para publicar a coleta de VPNs. O salvamento do mapa
permanece apenas uma publicacao derivada para esse dominio.

Os publicadores do arquivo compartilhado preservam os demais dominios e
deixam de criar `groups.vpns` quando o modo SQL estiver selecionado. Nao retiram
o arquivo inteiro; copias de apresentacao no cache do mapa nao sao fonte de
evidencia nativa. As respostas do mapa substituem suas listas de VPNs pelo
grupo SQL atual, mantendo o escopo de acesso, os demais tipos de equipamentos
e a VPN sem vinculo regional apenas nas visoes que permitem esse acesso.

Os testes isolam I/O e coletores e executam os caminhos reais de publicacao,
leitura, filtro de mapa/fluxo/exportacao e a rota com o template real de Regionais.
A ativacao explicita abaixo e seguida da conferencia no navegador do Rigel.
Publicar o codigo ou executar o ensaio nao seleciona backend e nao comprova
a saude real dos tuneis.

## Ativacao retomavel no Rigel

Depois de publicar esta versao, execute em PowerShell elevado na mesma conta
Windows da tarefa web, com os outros escritores de VPNs pausados:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\activate_vpn_observation.ps1' `
        -EnsaioDirectory 'E:\Sentinel\PostgreSQL\backups\vpn-observation-rehearsal-20261216_151345_694' `
        -ExpectedDigest 'b8f56fd1e80a7d0481ca1ef1903dc54f3b50cb4736c18a23c506c1a22b6f9e3c'
}
```

O script exige conta/SID da tarefa, instancia correta, pastas sem redirecionamento
e permissoes restritas do ensaio. Revalida o digest da copia aprovada e produz
um dump novo em `vpn-observation-cutover-<data_hora>`. O catalogo desse dump e
lido; sua restauracao nao e testada nesta etapa. Os ensaios anteriores validaram
a restauracao dos respectivos dumps isolados.

Depois de `ATIVAR SQL`, desabilita a tarefa web, para seus processos e confere
a parada. Copia o arquivo compartilhado inteiro para a pasta restrita de backup
e congela separadamente somente o grupo de VPNs. Mostra a captura atual e exige
`CONFIRMAR CARGA`; o digest atual pode diferir do ensaio porque coletas e campos
de publicacao continuam mudando. O contexto restrito registra o digest aprovado
no corte e o hash da copia, sem imprimir conteudo de VPNs.

Aplica o esquema 048 somente se ausente. A carga exige autoridade vazia, backend
anterior, parada web e igualdade entre o grupo atual e a copia congelada antes
da escrita e antes do commit. A verificacao considera somente VPNs, permitindo
mudancas em outros grupos sem afirmar snapshot atomico entre fontes.

Antes de selecionar flags, relê grupo SQL, cadastro regional, linhas normalizadas
e marcador em uma unica transacao somente leitura. Confere revisao 1, conteudo
integral da copia e evidencia normalizada, inclusive hash, quantidade e captura
do marcador. Fonte ausente, conflito ou erro SQL nunca equivalem a destino vazio.
Depois cria as duas flags sem sobrescrever arquivos existentes, confirma a
selecao, habilita a tarefa e inicia a web. Confere HTTP 200 e novamente o SQL.

O arquivo compartilhado permanece no projeto para os outros dominios. Nao ha
Move-Item ou remocao desse arquivo. Os publicadores novos deixam de recriar o
grupo nativo de VPNs, e suas leituras passam pelo SQL.

Se uma falha ocorrer antes de tentar carga, o script solicita reinicio do backend
anterior. Depois de uma tentativa de carga, preserva o estado e nao retorna
automaticamente a VPNs locais. Envie etapa e retorno sanitizado; nao repita carga.
A retomada usa `-Retomar -BackupDirectory` com a pasta exata informada no corte
e o mesmo digest do ensaio. Verifica contexto/copia e SQL antes de decidir se uma
autoridade vazia pode ser inicializada. Autoridade ja existente nunca e recarregada;
flags parciais podem ser completadas apenas se forem exatamente as previstas.

Depois do sucesso, conferir VPNs, Regionais, detalhe regional, mapa e fluxo neural
no navegador. Uma atualizacao explicita de VPNs deve ser seguida de:

```powershell
Set-Location 'C:\Automacao'
$py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
& $py -B -X utf8 scripts/database/migrate_vpn_observation.py --check-database
```

Esse comando confere a autoridade e o espelho no SQL sem ler o arquivo
compartilhado, consultar equipamento, executar coletor ou alterar backend.
Um aumento de revisao confirma publicacao aceita, nao a saude real dos tuneis.
