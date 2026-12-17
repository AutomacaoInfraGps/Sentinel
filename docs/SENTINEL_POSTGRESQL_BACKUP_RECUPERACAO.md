# Backup PostgreSQL e recuperacao isolada do Sentinel

## Estado confirmado em 17/12/2026

O operador confirmou as 14 persistencias primarias SQL, sem dominios pendentes
na auditoria consolidada. O servico `postgresql-sentinel-18` estava Running/Auto,
e `AutomacaoWebStartup` habilitada com gatilho de boot. Foram encontrados 81
dumps nas pastas de backup das migracoes; a busca por tarefas candidatas nao
encontrou backup automatico. Isso nao comprova retorno funcional apos reinicio.

## Rotina preparada

`postgresql_backup.py` usa exclusivamente localhost:5433/sentinel, a credencial
collector existente no DPAPI e os binarios PostgreSQL 18 instalados. Exige Rigel
fora de HML e rejeita variaveis PG* herdadas para nao redirecionar a conexao.
Nao registra novos segredos nem cria/altera roles ou permissoes SQL de producao.

O preflight verifica SELECT em tabelas e sequencias, RLS e objetos fora do
escopo implementado (foreign tables, materialized views e large objects). Se
algum item impedir o backup, retorna somente contagens e para antes de criar
backup ou tarefa. Nao conceder permissoes automaticamente nem ignorar objetos.

O primeiro preflight real encontrou SELECT ausente apenas nas duas sequencias
de IDs existentes. O operador concedeu SELECT especificamente em
`operacional.firewalls_id_seq` e `operacional.licencas_firewall_id_seq` ao
collector, em transacao conferida. O preflight seguinte confirmou 75 tabelas e
duas sequencias acessiveis. Nenhum GRANT global ou de UPDATE foi acrescentado.

O backup completo usa formato custom do pg_dump e snapshot exportado de uma
transacao REPEATABLE READ/READ ONLY. Uma lista privada de hashes das linhas de
todas as tabelas e produzida no mesmo snapshot. A lista e o dump sao armazenados
em `E:\Sentinel\PostgreSQL\backups\automatico` com ACL restrita a conta atual,
SYSTEM e Administradores. Nao sao exportados na saida de console.

O manifesto completo so e publicado depois de pg_dump retornar sucesso e
pg_restore conseguir listar o arquivo. O estado `ultimo-backup.json` permite
identificar o ultimo backup concluido. Falha deixa arquivos parciais fora da
lista de backups completos. Nao ha remocao automatica de nenhum arquivo antigo.
Exige ao menos duas vezes o tamanho atual do banco mais 5 GiB livres antes do dump.
O dump nao bloqueia as escritas normais; DDL concorrente pode fazer a rotina
parar pelo timeout de locks. A tarefa tenta novamente em caso de falha.

## Teste de restauracao

O teste pede a senha SQL existente de `sentinel_admin`, somente em memoria.
Confere porta, banco, usuario e diretorio `E:/Sentinel/PostgreSQL/data` antes
de criar um banco novo `sentinel_restorecheck_DATA_HORA`. Nao reutiliza destino
existente; revoga acesso PUBLIC no banco novo antes de restaurar. Nao usa
`--create`, `--clean` ou destino sentinel em pg_restore.
Para administrar a criacao, conecta a sentinel, onde o login administrativo ja
foi confirmado, e executa apenas CREATE DATABASE do nome novo e REVOKE nesse
nome. A carga pg_restore e a comparacao conectam somente ao banco isolado.

A restauracao e transacional, preservando owners e ACLs dos objetos do dump.
Depois, uma conexao READ ONLY compara todas as tabelas e seus conteudos com o
manifesto do mesmo backup, nao com producao que continua recebendo publicacoes.
O banco isolado fica preservado, com recibo `.restauracao.json` em caso de sucesso.
Uma falha nao ocasiona drop, repeticao ou restauracao automatica sobre producao.

Hashes de linhas nao validam valores correntes de sequencias, que nao seguem o
mesmo snapshot MVCC. A restauracao bem sucedida inclui os valores de sequencias
gravados no dump, mas o recibo nao afirma equivalencia com os valores vivos.

## Instalacao no Rigel

Na mesma conta Windows da tarefa web, apos publicar os arquivos:

```powershell
Set-Location 'C:\Automacao'
& '.\scripts\database\install_postgresql_backup.ps1' -Instalar
```

Sem `-Instalar`, somente preflight de leitura; `-SomentePlano` nao acessa o banco.
Com `-Instalar`, a ordem e: preflight, pasta protegida, primeiro backup, teste
de restauracao, credencial Windows da conta atual e registro da tarefa. A senha
Windows e entregue ao Agendador do Windows, nao a um arquivo do Sentinel.
O logon Password preserva o contexto DPAPI; nao usar S4U para esta tarefa.

`SentinelPostgreSQLBackupDaily` roda diariamente as 02:30 no horario local,
com StartWhenAvailable, limite de 30 minutos, IgnoreNew e tres tentativas de
reinicio em intervalos de cinco minutos. A instalacao aciona a tarefa uma vez
para testar o DPAPI no logon do agendador e aguarda ate 60 segundos. Nao
sobrescreve tarefa existente. Se ainda estiver rodando ao final, conferir seu
estado e resultado em vez de reinstalar. O primeiro backup manual e o teste
isolado nao substituem a confirmacao da execucao pelo agendador.

```powershell
Get-ScheduledTask -TaskName 'SentinelPostgreSQLBackupDaily' |
    Get-ScheduledTaskInfo |
    Select-Object LastRunTime, LastTaskResult, NextRunTime
Get-Content -LiteralPath 'E:\Sentinel\PostgreSQL\backups\automatico\ultimo-backup.json'
```

LastTaskResult zero confirma somente a ultima execucao; conferir tambem a data
e o arquivo indicado no recibo. A auditoria periodica e a copia externa ainda
precisam de uma politica operacional; esta rotina nao configura alertas,
retencao/exclusao ou transferencia para outro host/volume.

## Limites de recuperacao e inicializacao

O teste restaura no mesmo cluster com roles ja existentes. pg_dump de um banco
nao inclui criacao/senhas das roles globais ou a configuracao do cluster.
Nao equivale a ensaio de perda completa do servidor ou disco E:.
O dump tambem nao recupera sozinho o cofre DPAPI e seu perfil/chaves Windows,
flags/configuracoes do aplicativo, Excel compartilhado do SLA ou SQLite dos
agendamentos/historico de firmware. Esses artefatos permanecem fora desta rotina.

Nao reiniciar o Rigel durante a instalacao. O servico PostgreSQL e o gatilho
de boot web ja foram conferidos pelo operador; um reinicio real fica para uma
janela operacional planejada. Depois de um reinicio, conferir o servico, HTTP
`http://127.0.0.1:5000/healthz`, login/telas, tarefa diaria e executar novamente
`audit_primary_persistence.py --check-database`. Configuracao automatica nao e
prova de que todas essas superficies voltaram naquele boot.

Referencias: [pg_dump PostgreSQL 18](https://www.postgresql.org/docs/18/app-pgdump.html),
[pg_restore PostgreSQL 18](https://www.postgresql.org/docs/18/app-pgrestore.html).

## Retomada do primeiro backup confirmado

O dump `sentinel-20261217T184825621176Z.dump` foi confirmado pelo operador:
75 tabelas, 649154 bytes. A primeira restauracao falhou sem subetapa/SQLSTATE,
e a tarefa diaria nao foi instalada. Nao inferir senha incorreta ou causa SQL
especifica desse retorno generico.

A retomada valida novamente o manifesto e o hash do dump existente e cria
outro destino isolado novo. Nao repete pg_dump nem compara com a producao viva.
Em caso de sucesso, registra e testa a tarefa diaria. `-SenhaPopup` abre uma
janela que aceita Ctrl+V; e a senha SQL de sentinel_admin, nao a senha Windows.
Depois, o Agendador solicita separadamente a credencial Windows da conta web.

```powershell
& '.\scripts\database\install_postgresql_backup.ps1' -Instalar -SenhaPopup `
    -RetomarBackup 'E:\Sentinel\PostgreSQL\backups\automatico\sentinel-20261217T184825621176Z.json'
```

Os erros agora identificam subetapa, tipo permitido e SQLSTATE, sem mensagem
bruta de excecao. Se CREATE DATABASE foi tentado mas a resposta nao chegou,
o nome reservado e informado sem afirmar criacao confirmada. Nao repetir a
criacao automaticamente nem reutilizar um banco cujo estado e desconhecido.

## Restauracao confirmada; retomada somente do agendamento

O operador confirmou restauracao das 75 tabelas e igualdade com o snapshot do
backup em `sentinel_restorecheck_20261217_185606010571`, com producao preservada.
O cadastro da tarefa Windows falhou com 0x8007052e (usuario/senha rejeitados).
Isso nao invalida o backup ou o teste de restauracao ja concluido.

`-SomenteAgendar` exige `-Instalar -RetomarBackup`. Valida ACL, integridade do
dump e recibo `.restauracao.json` existente; nao pede senha SQL, nao cria outro
banco nem repete a restauracao. Recibos novos incluem o hash do dump; recibos
anteriores sao aceitos pelo nome unico na pasta protegida, com flags, nome de
banco e quantidade de tabelas conferidos. Nao e uma nova verificacao SQL dos
dados do banco isolado, que pode ter mudado depois do ensaio.

```powershell
& '.\scripts\database\install_postgresql_backup.ps1' -Instalar -SomenteAgendar `
    -RetomarBackup 'E:\Sentinel\PostgreSQL\backups\automatico\sentinel-20261217T184825621176Z.json'
```

Nesta retomada, a janela solicita apenas a senha WINDOWS da conta exibida (a
mesma SID da tarefa web), nao a senha SQL nem PIN. O registro usa o nome Windows
canonico dessa conta. Register-ScheduledTask agora usa ErrorAction Stop e
verifica retorno nao nulo. Uma falha impede consultar LastRunTime ou acionar
uma tarefa inexistente. Backup/recibo sao preservados para nova tentativa.
