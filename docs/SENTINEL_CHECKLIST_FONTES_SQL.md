# Fontes SQL no checklist consolidado

O bloco de seguranca de `executar_tudo.py` era montado por
`dashboard_security_sections._load`, que abria diretamente os JSONs antigos de
firewalls e admins. Com SQL exclusivo selecionado, esses arquivos nao sao mais
a fonte mantida pelo coletor: sua ausencia ou desatualizacao virava `{}` e
produzia cards zerados, mesmo com registros disponiveis nas telas.

O bloco agora usa `firewall_observation_storage.read` e
`admin_observation_storage.read` quando cada dominio esta selecionado em SQL.
Configuracao invalida ou falha SQL propaga o erro, sem ler JSON ou publicar
um novo checklist com zeros aparentando uma coleta concluida. Os filtros e
classificacoes existentes de regionais, manutencao, licencas e admins foram
preservados. A quantidade de APs operacionais pode diferir do inventario total
porque ocultos e equipamentos em manutencao continuam excluidos do checklist.

Para switches SQL, a coleta passa pelo inventario completo em lote ja usado
na atualizacao web e rele a publicacao SQL. Evita verificar e substituir o
agregado separadamente por switch. Falhas de publicacao/metadata sao exibidas
como erro da execucao, preservando o ultimo arquivo final concluido. O modo
legado mantem a verificacao anterior.

O card de replicacao passa a mostrar **Falhas / alertas**, somando os
controladores com falhas no resumo e os erros operacionais, como a tela web.
Essa soma e contagem de alertas, nao de controladores unicos. O total de
controladores e a contagem sem falhas no resumo nao sao reclassificados.

## Validacao no Rigel

Depois do pull e reinicio da web para carregar as mudancas do painel, gerar um
novo checklist pela acao normal. Conferir cards e detalhes de switches,
firewalls, licencas e admins contra as telas no mesmo periodo. A coleta pode
alterar estados entre as duas consultas: nao se afirma snapshot atomico entre
dominios ou igualdade com contagens antigas dos prints.

Os arquivos manuais de 22/12 foram confirmados no compartilhamento
`C:\Users\Public\Automacao\relatorio_preventiva\2026\12\22`. O ultimo
automatico informado foi em 15/12; investigar agendamento fica fora desta
correcao, conforme orientacao do usuario. Nao houve migracao de dados,
alteracao de DPAPI, tarefas ou configuracao do banco nesta mudanca.
