# Auditoria consolidada dos leitores

O comando `scripts/database/audit_readers.py` verifica as configuracoes e os
arquivos de telemetria dos 17 dominios preparados ate dezembro de 2026.
O dominio do sino pode representar o antigo leitor opcional ou a persistencia
SQL exclusiva, conforme a configuracao de backend, sem contar ambos.
Executar no Rigel, no perfil de producao, com o Python do Sentinel:

```powershell
& 'C:\Automacao\.venv31410\Scripts\python.exe' -B -X utf8 `
    'C:\Automacao\scripts\database\audit_readers.py'
```

Nao consulta PostgreSQL, HTTP, equipamentos ou cofre; nao inicia workers,
nao coleta dados, nao grava arquivos e nao exige abrir telas. Configuracoes
e telemetrias continuam sendo mantidas pelos leitores existentes.

Codigo de saida 0 significa que todos os leitores estao habilitados, com
telemetria recente e estado preparado, sem diagnostico ativo. Codigo 1 exige
examinar `dominios_a_verificar`; pode indicar leitor desabilitado ou status
ausente, vencido ou invalido. Nao autoriza ativacao ou reinicio automaticos.

Contagens sao cumulativas desde o inicio do processo, por superficie, e nao
representam equipamentos distintos. Fallback nao e automaticamente falha:
pode preservar manutencao, inatividade, edicao recente ou outra evidencia local.
Superficie sem uso observado nao e falha e nao exige navegacao manual.

Esta verificacao e de prontidao e uso observado, nao de equivalencia atual de
conteudo com o banco. Para um dominio com problema, usar sua auditoria propria
com `--check-database` quando disponivel. Nao somar os totais legados do leitor
com seus totais por superficie, pois representam as mesmas projecoes.

O resultado nao afirma migracao integral do Sentinel. Permanecem separados:
escrita e aprovacoes, historicos e relatorios fora dos escopos preparados,
telemetria de hipervisores/hardware, transmissoes WLAN e interferencia derivada,
associacoes nao aprovadas e fontes restritas. VM e certificados ainda nao
ganham sincronizacao automatica por este comando. Os arquivos de status sao
lidos sequencialmente, sem captura atomica entre leitores.

## Sino com persistencia SQL exclusiva

No modo `postgresql`, a configuracao desabilitada do antigo leitor e esperada.
O worker ja instalado verifica periodicamente o backend primario em transacao
SQL somente leitura e publica `persistencia_sql_preparada` no mesmo arquivo de
telemetria agregada. Essa verificacao nao le JSON operacional, nao grava marcas
e nao conta como acao de usuario. O consolidado apenas le esse status: continua
sem consultar SQL, sem iniciar worker e sem gravar arquivos.

O adaptador exige o novo modo, status recente e ausencia de diagnostico; status
do espelho antigo nao comprova prontidao do backend primario. Exibe
`backend: postgresql_exclusivo`, `fallback_local_permitido: false` e contadores
de operacoes `leitura`, `vista` e `dispensa`, confirmadas e falhas. Os contadores
sao somente da instancia/processo que publica o status e reiniciam com ela.
Nao somar processos ou tratar uma queda dos contadores como perda de marcas.

Confirmacoes de escrita sao contadas somente depois de sair do contexto de
conexao com commit confirmado. Nao contar probe com rollback, healthcheck,
simulacao ou auditoria como escrita. Uma falha/resultado incerto de commit nao
incrementa sucesso. `escrita_backend_observada: false` e normal sem novas acoes;
nao exige clicar no sino apenas para tornar a auditoria verde. Nem mesmo true
comprova interacao HTTP/navegador: chamadas internas tambem usam esse backend.
Falhas historicas nao invalidam sozinhas uma verificacao de saude recuperada.

`audit_notification_state_reader.py` seleciona automaticamente o novo backend.
Sem argumentos, consulta apenas configuracao e status. `--check-database`
valida o SQL atual sem criar eventos, acessar JSON legado ou alterar contadores
de acoes. As saidas e o arquivo de status nao incluem usuarios, IDs, mensagens
ou conteudo de estados; somente indicadores, contagens e horarios agregados.

## Observacoes De Admins Com Persistencia SQL Exclusiva

O dominio existente `monitor_admins` reconhece a autoridade de observacoes 044
quando configurada. O worker existente publica somente contagens, revisao e
horario de persistencia; nao consulta a baseline nessa verificacao. O consolidado
le esse status sem SQL e mantem 17 dominios. Status antigo, incoerente, com
diagnostico ou fora da validade nao comprova prontidao primaria. Uma falha nao
vira contagem zero de contas ou dispositivos.

`audit_admin_reader.py --check-database` confere explicitamente o SQL, sem
JSON, equipamentos, aprovacao ou eventos brutos. Contas observadas nao sao
pessoas unicas nem aprovacoes. Prontidao nao comprova coleta ou uso da tela.

## Replicacao Com Persistencia SQL Exclusiva

O dominio `replicacao_declarada` tambem reconhece a autoridade primaria quando
configurada. Usa a telemetria do worker existente, sem adicionar dominio/worker.
Revisao, horario de persistencia e contagens por fonte sao conferidos: local e
publica nao sao somados como controladores unicos. Fonte ausente e null, nao zero.
Prontidao SQL nao comprova saude do AD, coleta real ou uso da tela. Status antigo,
vencido ou invalido nao e aceito como prontidao primaria. O comando padrao continua
sem SQL; `audit_replication_reader.py --check-database` confere explicitamente a
autoridade sem ler arquivos de origem. A ativacao exige ensaio e corte proprios.

## Certificados Com Persistencia SQL Exclusiva

Quando o backend primario do relatorio estiver configurado, o dominio
`certificados_legados` reconhece o status primario publicado pelo worker ja
existente. O leitor opcional desabilitado nesse modo e esperado. Status de
espelho nao prova prontidao primaria. Contagens sao registros do relatorio,
nao certificados unicos nem consultas HTTP; nao exigem navegar ou executar coleta.
O modo padrao continua lendo apenas status/configuracao, sem consultar SQL.
`audit_certificate_reader.py --check-database` permite conferir a autoridade
explicitamente sem abrir o JSON. Nao afirma origem, chaves, confianca criptografica
ou migracao integral do Sentinel. O total permanece em 17 dominios.

## Consulta Explicita Dos Metadados De Switches

O modo padrao permanece local e sem SQL. Opcionalmente, executar
`audit_readers.py --check-switch-metadata` consulta a autoridade SQL de metadados
e inclui `persistencias_primarias.metadados_switches` na saida. Nao cria um
decimo oitavo leitor/worker: a contagem de leitores de telemetria continua 17.

Somente essa persistencia e consultada diretamente; os demais dominios continuam
conferidos por telemetria, sem revalidacao integral no SQL. A saida identifica
`postgresql_acesso_tentado` e `postgresql_acessado`; este ultimo pode ser null
quando nao foi possivel confirmar o acesso. O modo informado muda para
`auditoria_consolidada_telemetria_e_sql_somente_leitura`.

`todos_leitores_prontos` mantem seu significado anterior.
`todos_dominios_conferidos` exige tambem `estado_sql_confirmado: true` nos
metadados; e esse resultado que define o codigo de saida quando a opcao e usada.
Uma revisao SQL nao identifica automaticamente campo ou autor da edicao.
Nao ha leitura do JSON de metadados, escrita, coleta ou consulta a equipamentos.
Nao afirmar migracao integral do Sentinel ou CRUD pelo navegador com essa saida.

## Observacoes Primarias De Firewalls

Com as duas flags do backend primario, `firewalls` reconhece o status SQL
publicado pelo worker existente, mesmo com o leitor opcional do espelho
desabilitado. A auditoria padrao le somente configuracao e telemetria agregada.
`audit_firewall_reader.py --check-database` confere explicitamente a autoridade
sem abrir JSON ou consultar equipamentos. Revisao/contagens desconhecidas nao
sao convertidas em zero. Status antigo ou de espelho nao confirma prontidao
primaria. O total permanece 17 dominios e nao prova migracao integral.

## Observacoes Primarias De Switches

O dominio `switches` reconhece flags e status primarios com quantidade de
registros, revisao e horario de persistencia. O worker e o conjunto de 17 dominios
permanecem os mesmos. O modo padrao nao consulta SQL/JSON operacional, Zabbix,
SQLite ou jobs. `audit_switch_reader.py --check-database` confere explicitamente
a autoridade sem exigir cache nativo. Status antigo/de espelho ou contagens
desconhecidas nao confirmam prontidao primaria. Essa prontidao nao comprova nova
coleta, vinculos manuais revisados, CRUD pelo navegador ou migracao integral.

## Conferencia consolidada das autoridades SQL em 18/12/2026

`audit_primary_persistence.py --check-database` complementa a auditoria de
telemetria acima. Consulta as 15 autoridades migradas diretamente, sem depender
de arquivos de status de workers antigos e sem repetir cargas:

- Cadastro regional, servidores e links (039), incluindo os metadados descritivos
  ja armazenados no agregado. A cobertura dos campos continua disponivel em
  `sync_regional_metadata_catalog.py --current`; a descricao vazia preservada
  nao exige nova migracao nem equivalencia com o espelho 025/026.
- Metadados manuais de switches (040), baseline aprovada de admins (041).
- Certificados (042), replicacao AD (043), observacoes de admins (044).
- Observacoes de firewalls (045), switches (046), conectividade de servidores (047).
- VPNs (048), UniFi com APs/WLANs/radios (049), inventario de firmware (050).
- Cadastro de VMs (036-038) e marcas de notificacoes por usuario (035).
- Agendamentos, tentativas e rascunhos de firmware (051), pela leitura normalizada
  atual; nao abre o SQLite antigo nem importa o scheduler ou reexecuta jobs.

Cada dominio exige seu backend primario selecionado e consulta usando os
validadores de leitura existentes. VPNs, UniFi, cadastro regional e conectividade
usam tambem as conferencias de projecao oferecidas por seus auditores. Switches
conferem as identidades presentes e os vinculos publicados, sem afirmar
equivalencia integral dos demais campos de sua projecao. Cada consulta tem seu
snapshot; nao ha snapshot atomico entre os 15 dominios. Falha em um dominio nao
impede conferir os seguintes. O codigo de saida e 1 se qualquer dominio falhar.

A saida contem somente contagens, revisoes, verificacoes e diagnosticos fixos.
Nao exporta hashes de conteudo, identidades, mensagens de excecao ou valores
de credenciais. Usa a conexao SQL existente; nao resolve segredos de equipamentos.
Nao abre os cadastros JSON, SQLite, planilha, coletores ou aplicativo web.

Excecoes autorizadas: contatos SLA no Excel compartilhado e segredos no DPAPI.
Jobs/historico de firmware foram ativados em SQL exclusivo em 18/12/2026.
O levantamento das demais persistencias segue a matriz
[de escopo integral](SENTINEL_POSTGRESQL_ESCOPO_INTEGRAL.md).
Os espelhos antigos nao sao promovidos a fonte nem removidos por este comando.

No Rigel, sem parar o Sentinel:

```powershell
Set-Location 'C:\Automacao'
$py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
& $py -B -X utf8 scripts/database/audit_primary_persistence.py --check-database
```

`todos_dominios_do_escopo_confirmados` confirma apenas as persistencias listadas
naquele momento. Nao prova saude dos equipamentos, nova coleta, uso nas telas,
CRUD, restauracao de backup ou retorno apos reinicio. A auditoria nao altera
flags, dados, servicos, tarefas ou arquivos. A conferencia operacional de backup,
restauracao e inicializacao continua separada; nenhum arquivo antigo deve ser
removido com base somente neste resultado.
