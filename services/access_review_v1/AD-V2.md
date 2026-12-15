# Revisão de Acessos do AD V2

## Fluxo atual

A área Windows do Sentinel inicia a V2 nas revisões completas. O coletor fica em
`automation/ad_v2`; a V1 permanece disponível para remontar revisões anteriores.
O domínio é descoberto pelo executor Windows da coleta. Cada execução
consulta um domínio; não percorre relações de confiança ou outros domínios.

O coletor utiliza PowerShell 5.1, RSAT/ActiveDirectory e um processo separado,
autenticado com a conta técnica AD do cofre DPAPI. Somente AD e servidores usam
essa identidade; as automações web conservam sua execução atual. Os scripts devem cumprir
a política de assinatura da empresa; a integração Windows não usa ExecutionPolicy Bypass.

A tela envia modo, áreas e opção Windows à API Flask, que valida o pedido e o
coloca na fila. O runner inicia os processos de coleta; o front consulta o job
para mostrar progresso e histórico. O backend obtém o solicitante da sessão
autenticada e persiste a autoria com o pedido, sem aceitar autor ou origem mensal
enviados pelo navegador. As credenciais ficam no cofre DPAPI da conta Windows
do Sentinel. O executor AD recebe a senha apenas na chamada nativa de logon,
carrega seu próprio perfil e confirma a identidade antes da coleta.
Esse mecanismo não cria nem desbloqueia uma sessão gráfica.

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
- Inventário renovado do AD e consulta WinRM de usuários locais e membros diretos
  de Administradores dos servidores membros ativos. Não consulta SAM de DCs,
  computadores desativados ou candidatos sem confirmação de sistema servidor.

Os dados ficam em `instance/access_review/dados/execucoes/ServidoresWindows/AD-V2/<execucao>`.
`Resultado-AD-V2.json` identifica a coleta atual e os hashes dos arquivos finais.
No painel, a coleta Windows permite escolher `Evidências do AD`, `Extração do XLSX`
ou `Ambos`. O download contém somente os artefatos selecionados:
`Revisao-Acessos-AD.docx` e/ou `Usuarios-AD.xlsx`.
No modo `Ambos`, a consulta basica de estado dos usuarios atende as evidencias;
a consulta detalhada e o processamento dos dados do XLSX rodam em outro
PowerShell minimizado, sobre o mesmo DC, enquanto as evidencias sao preparadas e capturadas.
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

Os grupos de bloqueio de OU são reconhecidos pelo prefixo `GGS_Bloqueio_OU_`.
O prefixo genérico anterior não classifica grupos como bloqueio regional.

O DOCX reúne os servidores em `Servidores Locais`, com um subtópico por nome/IP
e evidências de usuários e Administradores abaixo dele. Evidências de falha e
registros de erro ficam em uma única seção final. As ACLs identificam principais
pelo catálogo e pela resolução de contas do Windows, com nomes fixos para os SIDs
conhecidos do sistema. O SID técnico é preservado, inclusive se não houver nome.

A preparação visual repete até cinco vezes a tentativa de foco de cada janela
antes de falhar. Geometria, foco do console e visibilidade continuam validados;
falhas permanentes bloqueiam os prints sem invalidar os dados já consultados.
O teste isolado de preparação visual do pacote r4 passou no Rigel em 07/12;
esse resultado confirma foco e posicionamento, sem validar a captura do lote.

## Consulta dos servidores locais

O bloco integra as opções Evidências do AD e Ambos. XLSX isolado e protótipo sem
interface mantêm seu escopo anterior. Planejamento não abre conexões WinRM.
Cada consulta tem limite de 60 segundos, com autenticação Kerberos pelo DNS do
servidor e encerramento do job após sucesso, erro ou timeout. Não utiliza RDP
nos destinos nem modifica contas, grupos, GPO ou firewall.

São preservados usuários desativados, nome completo, descrição, SID, último logon
e última alteração de senha quando disponíveis. Administradores são identificados
pelo SID do grupo; os membros diretos mantêm nome, tipo, origem e SID. Falhas não
viram grupos vazios. O destino retorna um único IPv4 de origem pela rota até o
coletor, aceitando interfaces virtuais. Um socket UDP consulta a origem escolhida
pelo Windows, sem enviar ou receber datagramas e sem depender de CIM. Não enumera
endereços secundários; loopback e endereços automáticos são descartados. Se as rotas aos IPv4
do coletor não confirmarem uma única origem, registra-se IP não confirmado com
aviso. O horário, o servidor e o IP aparecem nas capturas e nos títulos do DOCX.

No coletor, a leitura local evita WinRM para si mesmo. Se `Get-LocalGroupMember`
falhar, o coletor tenta enumerar o grupo via ADSI. Membros sem nome resolvido
mantêm seu SID e geram aviso no relatório e no log do Sentinel; os demais membros
continuam disponíveis. Uma falha de leitura mantém o bloco parcial e preserva
os registros recuperados. A automação não remove associações nem presume que
um SID sem resolução pertença a uma conta excluída.

GroupPolicy é necessário apenas para a verificação informativa da GPO. Seu GUID
pode ser substituído por `SENTINEL_AD_LOCAL_GPO_ID`; por padrão utiliza a política
de acesso definida para este projeto. Vínculos herdados são consultados uma vez
por OU. Filtros adicionais e vínculos a sites ficam indeterminados, sem presumir
aplicação. A ausência da GPO/módulo não interrompe o WinRM pelo inventário.

Inventários completos mantêm uma referência por domínio na raiz de saída
(`Inventario-Servidores-<hash>.json`). A primeira execução cria a referência;
as próximas registram adições/remoções de membros ativos. Falha na descoberta
não substitui a referência nem anuncia remoções. Alteração de visibilidade da
conta também pode mudar o inventário e precisa de análise operacional.

Avisos de cobertura, falhas WinRM e falhas parciais aparecem no relatório e no
log final do Sentinel. A revisão fica com pendências no histórico; os servidores
seguintes continuam. A consulta técnica não confirma aplicação efetiva de GPO
nem acesso efetivo de cada membro. O teste completo de 07/12 no Rigel retornou
dados locais de 38 dos 42 alvos e permitiu montar DOCX e XLSX. O teste direcionado
confirmou acesso negado ao CIM em `Find-NetRoute` na sessão WinRM; a seleção de
origem foi substituída por socket UDP. A coleta das 09h40 confirmou um IPv4 por
servidor nos 38 retornos, sem avisos de IP e sem falhas técnicas de captura.
Na amostragem visual, as duas primeiras imagens de `ACL-GERAL-001-permissoes`
apresentaram corte no topo do cabeçalho. Foi incluída validação dos limites do
console antes de salvar, com reposicionamento e redesenho da página em até três
tentativas. Os testes locais passaram; a correção precisa ser validada em captura
real. O usuário aprovou o layout do DOCX em 07/12; a execução pelo Sentinel ficou
para uma etapa posterior. As imagens originais não foram alteradas.

## Conta técnica, autoria e ativação

O cadastro `python -m services.access_review_v1.configure_credentials ad` grava
usuário e senha com entrada oculta no cofre DPAPI `CurrentUser`. Execute-o na
conta Windows que hospeda o Sentinel e, na execução pelo PAD, também na conta
técnica. O acesso AD fica em `.credentials/access-review-ad/<SID>/secrets.json`,
separado por identidade para impedir que um cadastro substitua o outro.
Cadastros anteriores no cofre compartilhado precisam ser refeitos para AD.
O cofre não é transferível para outra conta
apenas copiando seus arquivos; a identidade AD precisa estar no formato
`DOMINIO\conta`. Sem esse cadastro, novas coletas AD pelo painel ficam indisponíveis.

O backend inicia o PowerShell por `CreateProcessWithLogonW`, com perfil próprio,
suspenso até estar protegido pelo controle de processos. Só então libera a
execução. Não repassa o perfil do Sentinel, senhas de outros módulos ou a senha
AD por ambiente, arquivo ou linha de comando. O contexto temporário contém
autoria, caminhos e GUID informativo da GPO e é removido ao encerrar.

Nas execuções manuais, o documento e o histórico identificam o solicitante
autenticado. A conta técnica não pode solicitar a própria revisão pelo painel.
A entrada local `python -m services.access_review_v1.run_monthly` atribui a
execução a **Sentinel**, sem solicitante. Ela usa o mesmo bloqueio de execução
do runner, sem instalar agendamento. Remontar preserva autoria e horário originais.
A identidade real fica nos insumos técnicos restritos; não é exposta como autor.
Uma associação da conta a um grupo auditado continua sendo dado da auditoria.

O bootstrap define internamente `SENTINEL_AD_BOT_ACCOUNT` após confirmar a conta
real. No pacote independente, essa variável continua apenas identificando a
conta para o modo mensal; ela não troca a identidade nem autentica o processo.

Para ativação no coletor, precisam ser conferidos: logon permitido da conta,
acesso ao desktop interativo disponível, leitura dos scripts e do Python,
alteração nas pastas de dados/runtime, leitura delegada do AD e acesso WinRM
previsto na GPO. As ACLs do cofre ficam restritas à conta do Sentinel e à
administração; as pastas compartilhadas de execução permitem somente os
executores e a administração. Não são concedidos direitos automaticamente.

A implementação e os testes locais usam credenciais sintéticas. O cadastro
privado no Rigel, o logon real com outra conta e as capturas nesse contexto ainda
precisam de validação. A integração futura com Power Automate deve disponibilizar
a sessão gráfica; o executor atual não substitui essa etapa.
