# Observacoes De Firewalls E Licencas

## Escopo

O proximo dominio e `output/dashboard_firewalls_cache.json`: observacoes de
inventario/disponibilidade, licencas, evidencia anterior, firmware e overlays de
manutencao ja declarados. As tabelas normalizadas e o leitor SQL existentes
continuam como estao. Nenhuma alteracao de equipamento, credencial, coletor,
frequencia, aprovacao, regional ou janela de manutencao esta incluida nesta fase.

## Caminhos Conhecidos

`web_config.listar_firewalls` publica por `_salvar_cache_dashboard('firewalls', ...)`
e a atualizacao automatica de seguranca tambem chama essa rota. Uma coleta de
inventario falha ou vazia preserva a captura anterior, sem substitui-la por zero.
`_aplicar_ultima_licenca_valida` preserva vencimento/dias/data anterior com marca
explicita quando a consulta atual falha. Isso nao confirma validade atual.

A tela, o mapa, notificacoes, consultas/preventivas regionais e helpers de
inventario do FortiManager tambem usam fontes derivadas ou o cache. O caminho
regional ao vivo e distinto do cache completo e nao deve ser fundido na migracao.
Este levantamento nao afirma inventario completo de escritores externos.

## Preparacao Inativa

A 045 prepara `operacional.firewall_observation_runtime`, documento completo com
revisao e horarios de persistencia. Reutiliza os papeis existentes, nega PUBLIC,
reader/api, nao concede DELETE e nao altera tabelas normalizadas. Nao aplicar
essa DDL na producao nesta etapa.

`firewall_observation_repository` valida envelope e campos conhecidos, inclusive
licencas, firmware e datas formatadas, sem descartar campos extras. Preserva
textos, tipos numericos, null, ausencia de campos e ordem das listas. Bloqueia
campos desconhecidos/credenciais estruturadas, seriais duplicados sem fusao,
regional do registro divergente do agrupamento, NaN/Infinity e tipos invalidos.
URLs de firmware ficam limitadas ao HTTPS de documentacao Fortinet usado pelo
coletor, sem credenciais, query assinada ou protocolo executavel.
Nao recalcula licencas, manutencao, disponibilidade, firmware ou fuso horario.
Datas declaradas nao sao substituidas pelo horario de gravacao SQL.

A inicializacao e unica; mudanca de origem reverte a transacao. Atualizacoes
usam revisao esperada (CAS). Falha de commit nao confirma sucesso nem permite
retry automatico. O payload e restrito e pode conter motivos/detalhes internos;
nao e cofre de senhas e nao deve receber novas credenciais de autenticacao.

`firewall_observation_storage` prepara a fronteira opt-in futura. `begin(path)`
captura revisao e estado anterior da mesma leitura SQL antes da coleta;
`publish(path, payload, token)` consome o token uma vez. Conflito, caminho/mode
alterado ou SQL indisponivel nao gera JSON de fallback. Sem flags, permanece
legado e nao conecta ao SQL. Nenhum consumidor foi ligado a essa camada ainda.
As futuras flags seriam `instance/firewall-observation-storage.json` e
`instance/firewall-observation-sql-only.json`; NAO cria-las manualmente.

## Simulacao Completa

```powershell
& 'C:\Automacao\.venv31410\Scripts\python.exe' -B -X utf8 `
    'C:\Automacao\scripts\database\audit_firewall_observation_source.py'
```

Le apenas a fonte selecionada, com tamanho limitado e recusa de chaves duplicadas.
Exige publicacao declarada `success: true`, nao necessariamente equipamentos ou
licencas saudaveis. Saida agrega contagens e tipos de evidencia; nao publica
nomes, seriais, IPs, motivos, URLs ou credenciais. O digest cobre o documento
inteiro, incluindo ordem e evidencia anterior, sem converter datas.

`projecao_legada` reutiliza a auditoria existente do formato normalizado, mas
nao confere seu conteudo no banco. Uma data invalida pode ser preservada como
declaracao textual e continuar sinalizada nessa secao; nao e convertida para
valor presumido. A simulacao completa nao comprova sincronizacao SQL ou vinculos.
Campo desconhecido bloqueia a simulacao, informa somente a quantidade por nivel
e nao retorna digest. Fonte alterada durante a leitura tambem nao e confirmada.

O comando nao importa o aplicativo, abre DPAPI, conecta ao banco ou aos equipamentos,
grava arquivos ou troca backend. `--allow-empty` so permite simular explicitamente
um inventario vazio com sucesso declarado; nao autoriza apagar dados reais.

## Etapas Seguintes

Conferir a captura real do Rigel e integrar os consumidores/publicador, preservando
evidencias e restricoes de escopo. Fechar escritores concorrentes do espelho,
auditoria primaria, ensaio isolado e corte retomavel com backup, como nos dominios
anteriores. Nao reiniciar web nem repetir migracoes concluidas por esta preparacao.
