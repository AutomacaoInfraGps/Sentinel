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
