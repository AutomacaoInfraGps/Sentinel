# Observacoes completas de switches: preparacao SQL

## Fronteira com os metadados ja migrados

Os ajustes de modelo/local/CORE pertencem a `switch_metadata_storage` e a 040.
Esta etapa trata outra fonte: `output/switches_status_cache.json`, publicada por
`GerenciadorSwitches._salvar_status_cache`, contendo inventario/status recebido,
manutencao, motivos e textos de alertas. Nao repete a carga de metadados.
O gerenciador preserva entradas `local_only` nas atualizacoes do Zabbix e tambem
possui gravacoes de um unico switch, que hoje fazem read/modify/write do arquivo.
Esses dois comportamentos precisam de concorrencia explicita no futuro SQL.

O grupo `switches` do estado operacional e uma projecao derivada, nao substitui
a captura nativa. O inventario de firmware e os jobs SQLite sao outra fronteira:
nao sao lidos, copiados, migrados ou acionados por esta simulacao. Credenciais
permanecem no cofre; campos desconhecidos bloqueiam o digest sem serem impressos.

## Simulacao da fonte completa

```powershell
& 'C:\Automacao\.venv31410\Scripts\python.exe' -B -X utf8 `
    'C:\Automacao\scripts\database\audit_switch_observation_source.py'
```

A saida contem somente contagens/categorias e digest canonico do documento
completo. Nomes/hostids/IPs, motivos, alertas e valores dos campos nao sao
exportados. O digest inclui campos ausentes/nulos, texto dos motivos e ordem
dos alertas; nao e hash de credencial. Espacos, aliases e datas permanecem no
documento original, sem fusao de identidades ou inferencia de regional.

Identidade de Zabbix exige hostid decimal positivo; hostid numerico e textual
equivalentes nao podem representar duas entradas. `local_only=true` usa o nome
local segundo a separacao de origem ja existente, sem inventar hostid de Zabbix.
Nomes locais que colidem apos casefold bloqueiam a simulacao, nao sao fundidos.
Endereco/regional ausentes nao significam equipamento inexistente ou global.
Rotulo regional preenchido nao comprova vinculo SQL nem autorizacao AD.

O arquivo e limitado a 16 MB e lido novamente para conferir estabilidade.
JSON duplicado, nao finito, tipo invalido, data invalida, identidade repetida,
campo desconhecido ou alteracao durante a leitura impedem confirmar o digest.
Vazio exige `--allow-empty` para simulacao; nao autoriza apagar dados reais.

Este comando nao importa o aplicativo/gerenciador, abre cofre, acessa SQL/SQLite,
consulta equipamentos, grava fonte ou altera backend. Os testes usam somente
capturas sinteticas. Ainda e necessario conferir a captura real do Rigel antes
de definir a carga e integrar leitores/publicadores. Nenhuma DDL ou ativacao SQL
das observacoes de switches e executada nesta etapa.
