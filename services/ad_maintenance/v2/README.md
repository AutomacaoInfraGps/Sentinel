# Baseline regional - reservada para V2

Esta pasta preserva o modulo de baseline e o comando de decisao administrativa
para uma proxima versao. A V1 nao importa esse modulo, nao consulta grupos ou
Security, nao grava baseline e nao aplica decisoes regionais. Todos os seus
relatorios seguem somente para InfraEmails.

Nao incluir estes arquivos nas tarefas de producao da V1. A integracao com
coleta, notificacoes e configuracao devera ser retomada e homologada na V2.
O parametro BaselineStatePath e os avisos de decisao nao existem na V1.

O modulo RegionalBaseline.psm1 depende dos utilitarios do modulo principal.
As regras preservadas possuem testes sinteticos explicitos em Rules.Tests.ps1.
A documentacao abaixo registra o desenho reservado; nao e instrucao de
ativacao da V1.

## Baseline e suporte regional

As pastas Computadores das regionais fornecem as siglas pelos hostnames ja
organizados. A descoberta percorre niveis intermediarios sem lista fixa de
estados. A pasta central de pendencias nao alimenta as evidencias.

O vinculo com o suporte vem da aba **Security da pasta regional**, usando
`nTSecurityDescriptor`. A leitura inclui entradas explicitas e herdadas e cruza
o SID com grupos cujo Name ou sAMAccountName comeca por `GGS_Suporte_`.
O grupo pode estar armazenado em qualquer pasta do dominio. Sua localizacao e
seu sufixo nao determinam o vinculo.

Entradas Allow com direitos nao nulos permitem associacao. Deny para o mesmo
SID bloqueia a associacao automatica e fica registrado para revisao. Falha na
leitura da Security interrompe a coleta; nao publica uma baseline parcial.
`GGS_Suporte_Corporativo` e ignorado nessa selecao: Infra recebe os alertas pelo
campo `InfraEmails`, em copia no e-mail ou entrega separada no Teams.

Os membros dos grupos sao resolvidos recursivamente. Somente usuarios
habilitados, com e-mail e fora das pastas ignoradas, recebem alertas. Se houver
mais de um grupo ou regional para a mesma sigla, o backend compara os conjuntos
de destinatarios. Conjuntos iguais e nao vazios permitem suporte compartilhado,
sem escolher uma regional arbitrariamente. A resolucao dos destinatarios
revalida essa igualdade. Diferencas, grupos vazios ou falhas encaminham o alerta
somente para Infra e mantem a revisao administrativa.

`baseline-regionais.json` guarda evidencias, destinos, catalogo de permissoes e
pendencias. E substituido atomicamente somente depois da coleta completa.
`regional-decisions.jsonl` preserva escolhas e revogacoes com identidade Windows,
SID, data UTC e motivo. A coleta aplica as escolhas e revalida o vinculo pela
Security atual. Remocao do grupo ou da delegacao invalida a decisao.

## Decisoes administrativas

```powershell
# Listar pendencias atuais.
.\Resolve-RegionalBaseline.ps1 -StatePath C:\Sentinel\instance\ad-maintenance

# Escolher opcao, em PowerShell elevado.
.\Resolve-RegionalBaseline.ps1 -StatePath C:\Sentinel\instance\ad-maintenance `
  -RequestId <ID> -OptionId 1 -Reason 'Destino conferido'

# Outro destino: grupo e regional validados pela Security.
.\Resolve-RegionalBaseline.ps1 -StatePath C:\Sentinel\instance\ad-maintenance `
  -RequestId <ID> -GroupGuid <GUID> `
  -RegionalDN 'OU=Regional,OU=Regionais,DC=example,DC=invalid' -Reason 'Destino confirmado'

# Revogar; execute nova coleta antes de substituir a escolha.
.\Resolve-RegionalBaseline.ps1 -StatePath C:\Sentinel\instance\ad-maintenance `
  -Revoke -Server dc01.example.invalid -Prefix EST -Reason 'Revisao da regional'
```

A baseline precisa ter ate 24 horas. A escolha vale para a sigla naquele
dominio, e nao apenas para uma maquina. O comando exige administrador elevado,
audita a decisao e nao altera AD nem envia mensagens. `-WhatIf` nao a registra.
