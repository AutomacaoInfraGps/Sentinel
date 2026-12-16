# Conectividade dos servidores: fonte primaria SQL

## Escopo desta preparacao

Cadastro regional/servidores ja usa o repositorio regional SQL. Esta etapa trata
outra fronteira: `services/server_connectivity.py` ainda grava observacoes ICMP
em `output/server_connectivity/<sha256-do-ip>.json`. O coletor reaproveita uma
tentativa recente e preserva a ultima confirmacao quando a tentativa nova e
inconclusiva. As tabelas 029/030 e seu leitor sao hoje um espelho desse estado.
Nao repetir essas cargas nem alterar o cadastro regional para iniciar esta etapa.

O ping e uma observacao de conectividade do endereco, nao prova identidade,
hardware, servicos ou saude completa do servidor. `tempo_resposta` e a duracao
da verificacao, nao latencia medida de rede. Uma falha de execucao/interpretacao
nao deve ser convertida em offline; offline confirmado e outra situacao.

## Simulacao dos arquivos nativos

```powershell
& 'C:\Automacao\.venv31410\Scripts\python.exe' -B -X utf8 `
    'C:\Automacao\scripts\database\audit_server_observation_source.py'
```

Le apenas arquivos de nome hexadecimal de 64 caracteres com extensao `.json`.
Ignora `_monitor_status.json`, locks e controles de polling; nao considera esses
arquivos uma medicao de equipamento. Rejeita redirecionamentos de arquivo/pasta,
mais de 10 mil observacoes, arquivo acima de 128 KB ou leitura total acima de
32 MB. JSON duplicado/nao finito, campo desconhecido ou evidencia inconsistente
impede confirmar digest. Vazio exige `--allow-empty` apenas para simulacao.

Preserva separadamente tentativa, confirmacao, estado anterior, duracao e codigo
de erro. Usa o validador de evidencia ja existente: horarios completos com fuso,
tentativa nao futura e confirmacao coerente. Nao converte datas nem inventa
horario de medicao a partir do arquivo ou do momento da auditoria.

A lista e os bytes dos arquivos sao conferidos novamente. Isso detecta mudancas
durante a leitura, mas nao transforma os arquivos em um snapshot transacional.
O relatorio marca `snapshot_atomico_entre_arquivos: false`. Se detectar alteracao,
a simulacao nao confirma digest nem grava qualquer arquivo.

A saida contem contagens, categorias e um digest global canonico do conjunto.
Nao imprime hashes individuais, nomes de arquivos, IPs, erros brutos ou segredos.
Esse digest inclui o nome original de cada observacao e todos os seus campos;
nao e um hash de credencial nem prova de identidade do equipamento.

## Limites antes da carga

As contagens sao arquivos, nao servidores unicos ou alvos atuais do cadastro.
Um IP antigo pode ter deixado um arquivo na pasta. Esta simulacao nao abre o
cadastro regional, consulta SQL, aprova vinculos, funde identidades ou seleciona
quais arquivos podem ser descartados. Nenhum arquivo fora dos alvos e removido.

O resultado real do Rigel definira a proxima preparacao, incluindo leitura do
cadastro SQL, vinculos exatos por regional/ID/IP e guarda para troca de IP. O
futuro escritor precisa tratar concorrencia/reuso das coletas e preservar o
ultimo estado confirmado sem mistura com historico de outro endereco.

Nao foi criado ou ativado um backend nesta etapa. O comando nao importa o
aplicativo/coletor, abre cofre, executa ping ou hardware, acessa SQL, modifica
fontes ou reinicia a web. Dados de testes sao sinteticos e ficam em pastas
temporarias do desenvolvimento; nao executar testes unitarios no Rigel.

## Conferencia dos alvos atuais no SQL

A simulacao recebida do Rigel em 16/12/2026 confirmou 77 arquivos validos:
72 tentativas online e 5 offline. Isso ainda nao identifica quantos arquivos
correspondem ao cadastro atual. Nao presumir que a diferenca para uma contagem
anterior do cadastro represente arquivo obsoleto.

```powershell
& 'C:\Automacao\.venv31410\Scripts\python.exe' -B -X utf8 `
    'C:\Automacao\scripts\database\audit_server_observation_bindings.py' --check-database
```

O comando exige a autoridade regional SQL habilitada. Usa a conexao existente
do coletor e sua credencial protegida, sem resolver credenciais dos servidores.
Nao abre o cadastro JSON aposentado. Rejeita identidade duplicada ou IP
compartilhado por alvos ativos, em vez de escolher um servidor arbitrariamente.
Relaciona o nome nativo SHA256 do IP canonico aos alvos regional/ID/IP atuais;
isso nao comprova identidade fisica do equipamento nem a origem historica do IP.

Mostra apenas contagens: alvos com/sem observacao, arquivos fora dos alvos,
tentativas confirmadas/inconclusivas e estados confirmados. Arquivos de IPs
fora dos alvos ativos permanecem intactos. Uma conferencia confirmada com alvos
ausentes nao significa que existam observacoes para todos os servidores.

Confere novamente revisao/alvos SQL e lista/bytes dos arquivos. Mudanca ou erro
impede confirmar o resultado e o digest. Isso nao cria snapshot atomico entre
arquivos e SQL, nem confere nesta etapa a projecao normalizada das tabelas
029/030. Nao executa coleta, ping, escrita, troca de backend ou reinicio web.

A conferencia real do Rigel confirmou 77 alvos ativos na revisao regional 9,
77 observacoes presentes, nenhuma ausente ou fora dos alvos. Nesse instante,
74 tentativas estavam online e 3 offline, todas confirmadas. O cadastro atual
tem 77 servidores; a contagem antiga de 76 nao representa arquivo sobrando.

## Repositorio e consumidores preparados, ainda sem ativacao

`services/server_observation_repository.py` preserva o conjunto nativo completo,
incluindo tentativa, evidencia, estado anterior e texto de erro restrito. A
migracao 047 cria uma autoridade privada, sem alterar tabelas 029/030, roles
globais ou permissoes das telas. A integracao e opt-in; publicar este codigo
nao seleciona um backend e nao cria arquivos de configuracao.

Inicializacao exige todos os arquivos dos alvos ativos, sem falta ou sobra,
revisao regional exata e verificacao final da origem retornando `True`.
O escritor usa a mesma trava transacional dos escritores regionais antes de
conferir regional/ID/IP, impedindo trocar o vinculo durante a gravacao.

Publicacao individual compara a observacao anterior do alvo. Atualizacoes de
outros alvos podem ser preservadas e mescladas; um resultado concorrente do
mesmo alvo invalida a tentativa antiga. Reuso identico nao aumenta a revisao.
Tentativa anterior, confirmacao regressiva ou resultado contraditorio para o
mesmo horario confirmado sao rejeitados. Tentativa inconclusiva conserva
exatamente o ultimo estado confirmado, sem inventar offline ou uma medicao.
Primeira tentativa inconclusiva pode permanecer sem estado confirmado.

Os arquivos continuam sendo observacoes de endereco, sem prova da identidade
fisica de quem respondeu. As observacoes completas e sua projecao 029/030 sao
gravadas na mesma transacao. Falha de escrita ou conferencia da projecao
reverte ambas. A fonte inicial 029 permanece imutavel, e registros retirados
do cadastro mantem o historico; IP novo sem confirmacao nao recebe o resultado
do endereco anterior. Observacoes sem alvo atual permanecem no agregado privado.

Os escritores legados manual, inicial e automatico usam a mesma trava. Depois
que a autoridade 047 tem uma linha, publicacoes legadas sao recusadas pelo
estado SQL, mesmo sem as flags locais. A integracao nao muda roles globais.

`services/server_observation_storage.py` exige o par completo
`instance/server-observation-storage.json` (`backend: postgresql`) e
`instance/server-observation-sql-only.json` (`version: 1`), Rigel e modo de
producao. Par parcial, invalido ou indisponivel falha sem fallback JSON.
Esses arquivos nao sao instalados pelo ensaio.

No modo SQL, o coletor captura o vinculo e a observacao anterior antes do ping;
so retorna uma nova observacao depois da confirmacao transacional. Leitores
consultam autoridade e cadastro no mesmo snapshot SQL, sem abrir JSON nativo
nem usar o leitor opcional antigo. A mesma requisicao ou lote explicito de
projecao reutiliza um snapshot; outro lote consulta novamente. Nao existe
cache global que sobreviva a erro SQL e substitua uma leitura recusada.

Estado ausente e exibido como desconhecido, sem herdar status/medicao do
cadastro. Manutencao e inatividade continuam protegidas. Atualizacao em lote
aguarda todas as tentativas antes de projetar resultados e pula inativos.
Erro SQL ou conflito nao retorna sucesso e nao cria arquivo nativo de fallback.
O sinal de espelhamento e o leitor opcional antigo ficam desabilitados no modo
primario. Locks e `_monitor_status.json` continuam sendo controles locais,
separados das observacoes; eles nao provam confirmacao de equipamento.

## Ensaio isolado com rollback obrigatorio

```powershell
& 'C:\Automacao\scripts\database\rehearse_server_observation.ps1'
```

O script confere Rigel e a conta Windows da tarefa web, cria uma pasta restrita,
faz um backup de `sentinel`, congela os arquivos nativos e exibe contagens atuais.
A copia nativa e feita depois do dump para evitar trazer evidencia anterior
ao espelho restaurado. Digitar `ENSAIAR` aprova
esse conjunto; nao fixar o digest antigo de uma coleta que continua atualizando.
A copia tem formato agregado apenas para transporte e preserva todos os campos
e nomes nativos. Os arquivos operacionais nao sao modificados.

Depois cria banco novo restrito de nome
`sentinel_server_observation_rehearsal_...`, restaura o dump com permissoes e
aplica 047 somente nesse banco. Usa a credencial SQL existente do coletor,
sem pedir chave nova ou acessar credenciais dos servidores.

Testa a inicializacao pelo repositorio real na copia restaurada, com rollback e
fechamento obrigatorios de cada conexao, inclusive em falha. Confere autoridade
vazia depois e fingerprint privado do cadastro regional, servidores e tabelas
de conectividade e marcador 030 antes/depois. Fingerprints e conteudo restrito
nao sao impressos. A inicializacao agora tambem escreve e confere a projecao
normalizada na mesma transacao, antes do rollback. Nao executa consumidores
reais nem pinga equipamentos no ensaio.

O primeiro ensaio real aprovado foi
`sentinel_server_observation_rehearsal_20261216_095207_160`, com copia restrita
em `E:\Sentinel\PostgreSQL\backups\server-observation-rehearsal-20261216_095207_160`.
Confirmou 77 observacoes (74 online, 3 offline), revisao regional 9, rollback
e preservacao do cadastro/espelho. Aquela execucao precedeu a integracao
transacional da projecao; nao comprova esta gravacao conjunta nem ativacao.

O banco isolado, dump e copia restrita sao mantidos. Nenhum banco e removido,
backend e selecionado ou servico/equipamento e acionado pelo ensaio. A web e os
escritores de producao continuam funcionando. `-SomentePlano` exibe o plano sem
acessar dados. Testes unitarios usam dados sinteticos somente no desenvolvimento.

## Ensaio conjunto aprovado e ativacao retomavel

Em 16/12/2026, o Rigel confirmou a inicializacao conjunta da autoridade e da
projecao normalizada em `sentinel_server_observation_rehearsal_20261216_141005_854`.
Foram 77 observacoes (73 online e 4 offline), revisao regional 12, com
`projecao_normalizada_conferida: true`, rollback confirmado e cadastro/espelho
anteriores preservados. O digest aprovado foi
`de740b57fd695767ca8461105191ba3caeadc27e5879915112821e34139423b1`.
Este ensaio nao ativou producao nem comprova saude completa dos servidores.

`scripts/database/activate_server_observation.ps1` exige Rigel, elevacao e a
mesma conta Windows da tarefa `AutomacaoWebStartup`. Confere pasta restrita,
copia do ensaio e digest aprovado, contexto PostgreSQL e fonte inicial 029/030.
Depois cria backup novo, desabilita a tarefa, para a web e verifica a parada.
Outros escritores devem estar pausados conforme a confirmacao do operador.

O script congela a captura atual e pede `CONFIRMAR CARGA`; o digest pode ter
mudado porque o monitor continua coletando ate a parada. Aplica 047 somente
se ausente e inicializa somente autoridade vazia, com os arquivos nativos
equivalentes a copia, cadastro SQL versionado e transacao da projecao.
Confere depois observacoes e projecao, antes de instalar o par de flags.

Os arquivos de observacao de nome hexadecimal sao movidos individualmente para
`observacoes-servidores-retiradas` dentro da pasta privada do corte. O script
confere a uniao dos arquivos ainda presentes e dos ja retirados contra a copia
congelada, recusando duplicidade, falta ou conteudo divergente. Aplica ACL
explicita aos retirados antes do reinicio. Mantem locks, `_monitor_status.json`
e outros arquivos de controle no diretorio original. Nao remove diretorios,
dados historicos, bancos, roles ou arquivos nao pertencentes a observacoes.

So depois habilita a tarefa, inicia a web, aguarda HTTP 200 e confere a autoridade
e projecao SQL novamente. HTTP 200 nao comprova uso das telas ou coleta real;
essas conferencias continuam sendo feitas depois do corte. O dump novo fica
preservado com catalogo legivel, sem afirmar restauracao testada desse novo dump.

Em falha apos tentativa de carga, nao existe retorno automatico ao JSON.
`-Retomar -BackupDirectory <pasta-do-corte>` exige o mesmo digest do ensaio e
confere contexto/copia e SQL antes de decidir se falta carga. Uma carga existente
nao e repetida. Flags parciais e retirada parcial podem ser concluidas apos a
conferencia; revisao diferente de 1 ou conteudo divergente impedem retomada
automatica. A copia congelada e o contexto restrito permanecem como evidencia.

O migrador agora oferece `--check-database` sem ler JSON nativo. Com
`--verify-source --source <copia>`, tambem compara o conteudo integral; esse modo
nao deve ser usado para exigir igualdade com a copia inicial depois de novas
coletas. `--apply` exige confirmacoes explicitas, parada web e copia no destino
restrito do corte; nao seleciona backend. O verificador `--verify-native` e
somente leitura e permite conferir retirada parcial, sem mover arquivos.

Conferencia operacional depois da ativacao:

```powershell
& 'C:\Automacao\.venv31410\Scripts\python.exe' -B -X utf8 `
    'C:\Automacao\scripts\database\audit_server_observation.py' --check-database
```

Sem a opcao SQL, essa auditoria confere apenas configuracao. A auditoria
consolidada reconhece a leitura direta por requisicao/lote e nao usa o status
do antigo leitor opcional como prova de prontidao primaria. A opcao
`audit_readers.py --check-server-observation` inclui a conferencia SQL explicita;
nenhum desses comandos executa coletor, consulta equipamento ou acessa
credenciais de servidores.

## Resultado operacional do corte

O corte real foi concluido em
`E:\Sentinel\PostgreSQL\backups\server-observation-cutover-20261216_142833_975`.
Foram confirmadas 77 observacoes, revisao regional 12, commit, projecao e
retirada dos 77 arquivos nativos. O backend passou a PostgreSQL exclusivo e
a web retornou HTTP 200. A captura do corte declarou 71 online e 6 offline;
isso nao e uma afirmacao permanente da saude dos servidores.

Uma conferencia posterior confirmou cadastro SQL com 52 regionais e 77
servidores, sem leitura do cadastro JSON. A autoridade de conectividade estava
na revisao 617, com os 77 alvos observados e projecao consistente, confirmando
gravacoes posteriores ao corte. Revisoes individuais nao sao coletas completas.

Foi encontrado um conflito na selecao de switches dos cards regionais: a tela
misturava um inventario operacional separado com a autoridade SQL de switches.
Os 173 switches/vinculos SQL estavam consistentes. A leitura dos cards foi
corrigida para selecionar diretamente a autoridade e os vinculos SQL, sem
alterar dados ou flags. O operador confirmou que a pagina voltou a aparecer
apos a atualizacao. Nao repetir a carga de conectividade para tratar outras telas.
