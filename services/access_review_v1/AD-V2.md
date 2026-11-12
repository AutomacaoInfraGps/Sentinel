# Revisão de Acessos do AD V2

## Fluxo atual

A área Windows do Sentinel inicia a V2 nas revisões completas. O coletor fica em
`automation/ad_v2`; a V1 permanece disponível para remontar revisões anteriores.
O domínio é descoberto pela sessão Windows que executa o Sentinel. Cada execução
consulta um domínio; não percorre relações de confiança ou outros domínios.

O coletor utiliza PowerShell 5.1, RSAT/ActiveDirectory e a identidade Windows
real do processo. A autoria é essa identidade; a conta do bot é definida somente
na configuração local SENTINEL_AD_BOT_ACCOUNT, no formato DOMINIO\conta. O usuário autenticado no navegador não é impersonado.
Não são utilizadas credenciais em arquivo para o AD. Os scripts devem cumprir
a política de assinatura da empresa; a integração Windows não usa ExecutionPolicy Bypass.

O Python utilizado na montagem é o mesmo do Sentinel. A V2 usa a biblioteca
padrão, sem novas dependências em requirements.txt. Não requer Word ou Excel.
O DOCX é montado pelo código, sem modelo externo.

## Coleta e documentos

- Grupos administrativos padrão por SID, membros e permissões no escopo definido.
- Descoberta das OUs e dos grupos opcionais de suporte/bloqueio; ausência desses
  grupos não interrompe a revisão e não gera seções vazias.
- Capturas reais do PowerShell com Sistema > Sobre e o relógio da barra de tarefas.
  O cabeçalho inclui coletor, DC e IP resolvido do DC; falha de DNS não interrompe a coleta.
- Seções por caminho de OU, em ordem alfabética, e títulos com regional, conteúdo
  e grupo. Delegações compartilhadas recebem explicação baseada nas ACLs coletadas.
- DOCX em retrato, classificação Restrita, rodapé e PNGs compactados sem perda.
- Excel com ativos e desativados: Grupo, Login, Nome, Email, Cargo, Departamento,
  Último logon e Ativo. Grupos visíveis e exclusão condicional de
  Instalacao_Dominio seguem as regras homologadas no piloto.
- Inventário de servidores do AD. Acesso local a servidores não é executado.

Os dados ficam em `instance/access_review/dados/execucoes/ServidoresWindows/AD-V2/<execucao>`.
`Resultado-AD-V2.json` identifica a coleta atual e os hashes dos arquivos finais.
No painel, a coleta Windows permite escolher `Evidências do AD`, `Extração do XLSX`
ou `Ambos`. O download contém somente os artefatos selecionados:
`Revisao-Acessos-AD.docx` e/ou `Usuarios-AD.xlsx`.
No modo `Ambos`, a consulta basica de estado dos usuarios atende as evidencias;
a consulta detalhada e o processamento dos dados do XLSX rodam em um runspace
separado, sobre o mesmo DC, enquanto as evidencias sao preparadas e capturadas.
O XLSX continua incluindo ativos e desativados conforme as regras existentes.
Cada frente tem seu contexto; falhas da exportacao sao registradas e a coleta
so e finalizada depois de aguardar a consulta detalhada. As consultas ocorrem
em momentos diferentes e nao constituem um snapshot transacional do AD.
As coleções, JSONs, imagens e documentos permanecem locais, fora do repositório.

Falhas ficam no documento e no resultado da execução. Documentos com pendências
podem ser baixados, mas a revisão continua em FALHA; não são classificados como
uma coleta completa e suas imagens não são removidas. Não se repete automaticamente
uma coleta da V2 que já produziu um resultado com pendências.

Gerar novamente usa o JSON e as imagens preservadas, conferindo os hashes,
sem nova consulta ao AD. Evidências não podem sair da pasta daquela execução.
A limpeza de capturas segue a configuração existente, somente após sucesso do lote.

Não há classificação automática de contas como CLT, Terceiro ou Genérico:
employeeType não está preenchido e ainda falta uma fonte corporativa confirmada.

## Conta do bot na configuração local

Defina SENTINEL_AD_BOT_ACCOUNT no ambiente do processo Windows que inicia o Sentinel,
com a identidade completa DOMINIO\conta, igual à identidade Windows real.
Exemplo fictício no PowerShell: $env:SENTINEL_AD_BOT_ACCOUNT='DOMINIO\bot.exemplo'.
Reinicie o processo do Sentinel após configurar; uma variável definida em outro
terminal não modifica o ambiente de um servidor já em execução. O runner repassa
apenas essa configuração adicional ao coletor, sem repassar senhas de outros serviços.
Sem configuração, o modo automático mantém a autoria manual real; o modo Mensal
explícito é bloqueado. Com configuração, a autoria mensal exige coincidência de
domínio e conta com a identidade real. Não registrar o valor corporativo em fontes
ou exemplos versionados. A variável identifica a conta; não autentica nem eleva permissões.
