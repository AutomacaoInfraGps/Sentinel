# Escrita do cadastro de regionais e servidores

## Retomada em 11/12/2026

O operador confirmou 17 leitores prontos no Rigel e conferencia SQL de switches
sem divergencia. Isso confirma prontidao, nao migracao integral ou validacao de
todos os fluxos. O sino permanece em PostgreSQL exclusivo, com leitura e escrita
observadas sem falhas na captura enviada.

O operador concluiu a ativacao do modulo separado de VMs em PostgreSQL exclusivo,
com zero VMs e marcador SQL presente. Confirmou HTTP 200 e auditoria primaria
pronta, sem leitura do JSON. O CRUD no navegador ainda nao foi exercitado.
Nao repetir carga, migracoes, criacao de chave ou alteracao de backend de VMs.

## Fronteira atual localizada no codigo

- `GerenciadorRegionais.salvar_regionais` grava a estrutura completa em arquivo
  temporario e substitui `estrutura_regionais.json`. Depois solicita publicacoes
  paralelas de servidores e links. Arquivo e SQL nao formam uma unica transacao.
- Inclusao, alteracao e remocao de servidores regionais chamam esse escritor.
  Alteracoes de regionais e links tambem compartilham a mesma estrutura.
- A API `api_salvar_servidor_regional` chama o gerenciador regional. Trocar apenas
  o leitor SQL da tela nao muda a fonte de autoridade dessas gravacoes.
- O gerenciador legado `GerenciadorServidores` possui outro escritor de
  `servidores.json`, incluindo importacao e CRUD. Nao e correto assumir que os
  dois cadastros sao identicos ou fundi-los automaticamente.
- As rotinas regionais possuem suporte a referencias de senha no cofre existente,
  condicionado a configuracao do cadastro. Essa leitura do codigo nao comprova
  que todos os arquivos produtivos ja usam referencias. Nao ler ou exportar
  credenciais para produzir este levantamento.
- Links automaticos do web tambem chamam salvar_regionais, inclusive em lote;
  nao sao apenas campos cadastrais editados pelo operador.
- executar_tudo le servidores pelo gerenciador, mas o indice regional e os links
  Fortigate possuem leituras diretas do arquivo. Esses caminhos precisam de
  adaptadores antes de retirar a fonte compartilhada, sem mudar a coleta.
- Publicadores SQL de APs, WLANs, switches, VPNs, metadados e contatos SLA ainda
  usam a estrutura regional. Este mapa nao declara esses consumidores migrados.

## Limite desta etapa

`scripts/database/audit_server_persistence.py` analisa somente quatro arquivos de
codigo dos gerenciadores, web e consolidado com AST. Lista funcoes conhecidas e
chamadas esperadas, sem importar os
gerenciadores ou o aplicativo. Nao abre cadastros, cofre ou conexao SQL.

Nao e um detector completo de escritores: aliases, chamadas dinamicas, processos
externos e fluxo de execucao nao sao resolvidos. Uma chamada localizada nao
comprova que foi executada nem que houve commit. Arquivo ausente, sintaxe invalida
ou contrato conhecido nao localizado produz resultado nao confirmado. Chamadas
diretas aos escritores conhecidos fora das funcoes mapeadas tambem bloqueiam o
resultado, incluindo funcoes aninhadas e escopo de modulo nesses arquivos.
O relatorio limita-se a nomes de codigo, linhas e chamadas conhecidas; argumentos
e literais nao sao exportados. Isso nao detecta aliases ou todos os escritores.

## Proxima implementacao delimitada

Preparar a persistencia transacional do cadastro regional efetivamente utilizado
antes de qualquer corte. Preservar codigos, escopo AD, IDs e vinculos; separar
cadastro de observacoes operacionais. Catalogar os consumidores da estrutura
compartilhada antes de retirar o JSON, incluindo links e outros escritores.

Nao migrar credenciais, substituir o cofre ou mudar monitoramento nesta entrega
de cadastro regional. A ativacao vazia do modulo separado de VMs tem procedimento
proprio, ja concluido para o cadastro vazio. Qualquer dependencia que impeca separar o
cadastro deve ser apresentada antes de ampliar o escopo. A politica alvo continua
SQL exclusivo quando ativado, com erro explicito na indisponibilidade, sem criar
um novo fallback operacional JSON.

Nenhum comando de producao, parada, DDL ou alteracao de backend faz parte deste
levantamento. O corte futuro depende de testes sinteticos, revisao de permissao,
backup e um roteiro especifico aprovado para o cadastro em uso.
