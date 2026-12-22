# Preparacao da escrita exclusiva de VMs

## Situacao atual

O sino ja usa PostgreSQL exclusivo. VMs ainda nao: o leitor SQL existente
projeta apenas o cadastro revisado e nao substitui o armazenamento de acesso,
observacoes ou gravadores locais. A auditoria anterior do Rigel encontrou uma
VM; esta entrega nao le novamente o cadastro nem confirma sua contagem atual.
Nenhuma tabela, configuracao de backend ou credencial foi alterada nesta etapa.

O proximo dominio selecionado e VMs, incluindo todos os gravadores conhecidos,
nao somente a pagina web. Existem campos username/password no contrato legado;
nao copiar o objeto bruto para uma coluna JSONB de inventario ou para relatorios.

## Mapa estatico dos gravadores

`scripts/database/audit_vm_persistence.py` analisa AST de quatro arquivos de
codigo sem importar o aplicativo, ler data/vms.json, acessar SQL/cofre ou executar
coletores. Pode rodar no desenvolvimento; nao requer parada nem permissao SQL.
Exporta apenas nomes de arquivos/funcoes, linhas, hashes de codigo e indicadores.
Nao exporta literais do codigo, nomes de VMs, IPs, contas, senhas ou payloads.

Foram identificados sete pontos de abertura para gravacao no caminho padrao:

| Arquivo | Funcoes |
| --- | --- |
| web_config.py | carregar_vms_cadastradas, cadastrar_vm_no_sistema, remover_vm_do_sistema, atualizar_status_vm, verificar_vm |
| vm_manager.py | verificar_vm_completo |
| gerenciar_vms.py | GerenciadorVMsLocal._salvar_vms |

O carregador cria um JSON vazio quando o arquivo nao existe. Por isso, rotas de
leitura tambem aparecem como chamadores transitivos de um gravador. No modo SQL
futuro, ausencia do arquivo nao podera recria-lo ou substituir estado por vazio.
`api_verificar_vm` chama o gravador de vm_manager.py, nao o verificador local de
web_config.py. O gerenciador CLI tem cadastro, exclusao e ajuste de regional que
chamam seu salvador. executar_tudo.py le o mesmo cadastro para suas rotinas.

O inventario e limitado aos quatro arquivos explicitamente permitidos e aos
padroes estaticos resolvidos: open, Path.open/write_text/write_bytes, aliases,
join/divisao de caminhos e atributos/defaults do construtor. Nao e uma prova
de execucao, alcancabilidade ou completude do repositorio. Chamadas dinamicas,
imports entre modulos, wrappers desconhecidos e caminhos vindos de parametros
podem exigir revisao adicional. Alteracoes de codigo mudam linhas e hashes.

## Correcao imediata de fronteira web

As APIs de cadastro e verificacao devolviam diretamente o resultado que pode
conter a VM inteira, inclusive password. Agora passam pelo mesmo sanitizador
das APIs de consulta antes de serializar. A pagina e o relatorio tambem recebem
copias sanitizadas, nunca o registro de acesso original. O sanitizador deixou
de referenciar uma variavel FortiManager inexistente para entradas nao objeto.

O filtro remove recursivamente chaves conhecidas de segredo em objetos/listas,
ignorando caixa, incluindo password/senha, tokens e credential_ref. Preserva
status, datas ausentes, dados de exibicao e username, que e identidade operacional
e nao segredo autenticador. Nao modifica o objeto original, o arquivo, a coleta
ou a credencial entregue internamente ao cadastro/verificador.

Isso NAO e redacao generica de texto livre: uma senha digitada em description,
mensagem, log ou retorno remoto continua exigindo revisao. Tampouco criptografa
ou retira senhas existentes do JSON. A retirada do arquivo so podera ocorrer
depois da migracao integral dos consumidores e das credenciais.

## Contratos para a proxima implementacao

- Centralizar leitura, cadastro, exclusao e atualizacoes por ID num repositorio
  SQL, inclusive os caminhos CLI, coletor e verificacao fora do web. Nao substituir
  a lista completa a partir de uma leitura antiga: concorrencia exige transacoes.
- Separar inventario, declaracoes e referencia de credencial. Reutilizar o cofre
  existente como alternativa a senhas em tabelas comuns exige ensaio sob a conta
  Windows executora e procedimento de recuperacao; nenhum segredo foi movido agora.
- Manter exclusao/alteracao atomicas, erro explicito de banco e nenhuma gravacao
  em JSON como fallback. Uma falha nao pode retornar sucesso ou lista vazia.
- Trocar o ID baseado em segundos por identidade resistente a colisoes, sem
  renumerar registros existentes. Tratar duplicidade de IP na transacao SQL.
- Preservar o vinculo RJ ja revisado. O CLI atual pode ajustar rotulos RG_*;
  isso nao autoriza inferir novos vinculos ou fundir VMs com servidores.
- Separar disponibilidade por ping de estado do hipervisor. O verificador local
  de web_config declara campos de hardware simulados; nao promove-los a medicao
  real no SQL. Hardware e details preservados como declaracao exigem origem clara.
- Desativar o leitor/gravadores legados somente na troca controlada, depois de
  backup restrito, validacao de conteudo, parada dos escritores e teste SQL real.

Nao ha migracao SQL exclusiva de VMs nem nova carga para executar nesta entrega.
Testes usam AST, respostas Flask isoladas e dados sinteticos, sem consultar VMs.

A base de repositorio comum esta descrita em
`SENTINEL_POSTGRESQL_VMS_REPOSITORIO.md`: CRUD transacional, declaracoes separadas
e blob de credenciais protegido por DPAPI no proprio banco. Ainda sem hooks ou
ativacao; 036 nao foi aplicada. Agrupar consumidores/importador antes do deploy.
