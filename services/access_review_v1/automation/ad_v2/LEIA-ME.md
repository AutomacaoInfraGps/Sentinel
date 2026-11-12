# Piloto AD V2 — versão 1.39

Coletor PowerShell independente, executado em um domínio por vez. Consulta o AD
sem alterar seus objetos e captura o console real com Sistema > Sobre ao lado e
a data/hora da barra de tarefas do Windows. A V1 e o pacote anterior foram preservados.
O cabeçalho mostra "Coletor: NOME | DC: NOME | IP: ENDEREÇO". O IP é do DC
consultado, resolvido uma vez por execução e salvo em IPServidorConsultado no JSON.
Prioriza IPv4; usa IPv6 se necessário. Se a resolução falhar, mostra "Não resolvido"
e continua a coleta. O endereço resolvido não é uma medição da conexão TCP utilizada.

## Executar

### Execução completa do AD com DOCX e Excel

Extraia o pacote inteiro na máquina autorizada do domínio que será auditado.
Requer Windows PowerShell 5.1, módulo ActiveDirectory (RSAT), conta com leitura
dos objetos auditados e Python 3.10+ disponível no comando python para a montagem.
Execute na pasta extraída:

```powershell
.\Iniciar-RevisaoAD.cmd -ModoExecucao Manual
```

Consulta os grupos padrão, os grupos opcionais de suporte/bloqueio vinculados às
OUs compatíveis e os grupos delegados na OU comum, incluindo
GGS_Computadores_Dominio quando existente. Exporta os usuários ativos e tira
todas as capturas desse escopo.
Ao final monta Revisao-Acessos-AD.docx e Usuarios-AD.xlsx na pasta indicada
no console: %LOCALAPPDATA%\Piloto-AD-V2\DATA-HORA-ID, salvo PastaSaida informada.
Mantenha a sessão desbloqueada, com barra de tarefas visível; não minimize o RDP
durante os prints. O pacote respeita a política de execução/assinatura corporativa.
Não inclui certificado de assinatura nem muda a política da máquina.

### Consulta do XLSX em paralelo

O console principal primeiro consulta os campos mínimos para as evidências.
Depois abre outro PowerShell **minimizado**, com a mesma identidade e o mesmo DC,
para consultar todos os usuários e os campos do XLSX, incluindo desativados.
O primeiro console segue com as capturas do AD. Ao concluir as fotos, preserva
os resultados e fecha as janelas de evidência antes de aguardar o XLSX.

Pelo Sentinel, esse marco libera Linux, ADManager e Firewalls, um por vez,
enquanto a consulta completa continua em segundo plano. A conclusão do lote
aguarda o XLSX e valida os documentos. Falha no XLSX não repete fotos já salvas.
O pacote independente executa somente AD, não as outras revisões.
Arquivos temporários da consulta contêm dados restritos, ficam na pasta da
execução e são removidos ao finalizar a consulta; interrupções abruptas podem
deixá-los nessa pasta. Não os publique no Git.

O Excel contém, nesta ordem: Grupo, Login, Nome, EMAIL, Cargo, Departamento,
Último Logon e Ativo. Nome é o nome completo, sem abreviação.
Ativo mostra Sim ou Não conforme Enabled do AD. Inclui ativos e desativados.
Mantém uma única linha de tabela por usuário, com cada grupo em uma linha dentro
da célula. A altura é de 22 px por grupo a 96 DPI: três grupos ocupam 66 px.
Respeita o limite do Excel de 409,5 pontos de altura por linha; o conteúdo da
célula não é descartado. Valores longos podem ser lidos na barra de fórmulas.
O título fica em uma única célula, sem mesclagens.
Inclui vínculos diretos, aninhados e o grupo primário no catálogo visível; não faz
consultas individuais por usuário. O Excel apresenta apenas Administrators,
Domain Admins, Enterprise Admins, Schema Admins, Account Operators, Backup Operators,
Print Operators e GGS_Suporte_*, exceto GGS_Suporte_Instalacao_Dominio,
que fica oculto na coluna. Os grupos padrão são identificados por SID.
Os demais grupos não aparecem nessa coluna, inclusive grupos de Wi-Fi, replicação
de senha e listas de distribuição. Domain Users aparece somente quando a associação
está confirmada e não há nenhum dos grupos selecionados. Essa seleção é exclusiva
do Excel; não muda as evidências do DOCX nem os grupos salvos no JSON.
Cargo e departamento usam maiúsculas e as
abreviações de termos conhecidos (Administração = ADM., Auxiliar = AUX.,
Gerente = GER., Coordenador = COORD., Supervisor = SUPERV., entre outros).
Analista permanece por extenso. Células sem informação exibem um hífen.
O JSON mantém os valores originais.
O DOCX recompacta automaticamente as imagens PNG sem perda: preserva pixels,
resolução, cores, data/hora e metadados. Os prints na pasta evidencias e seus
hashes permanecem originais. Não exige biblioteca adicional. Se a otimização
não diminuir a imagem ou não puder ser aplicada, usa o PNG original.
O manifesto informa os bytes das imagens antes/depois da compactação.
Na apresentação de cargo/departamento, palavras conhecidas com caracteres já
perdidos na coleta antiga (por exemplo, OPERA��ES) são recuperadas antes da
abreviação. Caracteres inválidos restantes são removidos da apresentação,
sem pontos de interrogação ou avisos adicionados ao campo.
Isso não corrige o cadastro do AD nem altera os dados brutos salvos.
Último logon é a informação aproximada e replicada do AD, no formato HH:MM - DD/MM/AAAA.
Coletas anteriores sem a lista de grupos exibem [PARCIAL] ou NÃO COLETADO na coluna e exigem
nova coleta para completar essa coluna. O cabeçalho GPS usa texto com tamanhos
diferentes na mesma célula, sem depender de arquivo de logo ou acesso à internet.

Esta execução completa cobre o escopo AD descrito abaixo; não coleta usuários
e administradores locais dos servidores membros nem procura qualquer grupo com
permissão de alteração. Essa busca genérica de grupos privilegiados ainda não
tem critério aprovado e não foi adicionada ao pacote.

### Coletar nos domínios e montar os documentos localmente

```powershell
.\Iniciar-RevisaoAD.cmd -SomenteColeta
```

Este modo consulta os dados do domínio, inclusive os usuários para o Excel,
e tira os prints do escopo atual. Salva Coleta-Piloto.json, Resumo.txt e a pasta
evidencias, sem executar Python ou montar DOCX/XLSX nessa máquina.
Não exige Python no servidor de coleta. Mantenha a sessão desbloqueada durante
as capturas. Execute em cada domínio com a conta autorizada e copie a pasta
COMPLETA de cada execução para a máquina onde os documentos serão montados.
Não combine -SomenteColeta com -SomenteConsulta ou -ColetaExistente.

Os iniciadores mantêm o PowerShell aberto para mostrar o resultado ou erro.
A janela CMD usada pelo atalho pode fechar ao abrir o console PowerShell.
Falhas depois que Preparar-RevisaoAD.ps1 começou são registradas em
%LOCALAPPDATA%\Piloto-AD-V2\inicializacao\*.log (ou na PastaSaida informada).
O log informa etapa e código, sem transcrição das consultas ou exceções brutas.
Se a política impedir o próprio script de iniciar, a mensagem fica no console,
mas esse log não pode ser criado. Não alteramos nem contornamos essa política.

Na máquina local com Python 3.10+, a montagem dos arquivos salvos usa:

```powershell
python -I .\Gerar-RevisaoAD.py 'CAMINHO-REAL\Coleta-Piloto.json'
```

Essa montagem usa os dados e prints daquela execução, sem consultar o AD novamente.

### Revisão com dados, Excel e documento

```powershell
.\Iniciar-RevisaoAD.cmd
```

Faz a coleta do domínio e das regionais, exporta os usuários e o inventário AD
de servidores e monta Usuarios-AD.xlsx e Revisao-Acessos-AD.docx na pasta
da execução. A montagem requer Python 3.10+, sem bibliotecas adicionais e sem
Word/Excel instalados. Nenhum instalador ou pacote é baixado automaticamente.

Para trazer os dados e gerar os arquivos sem abrir telas nem tirar prints:

```powershell
.\Preparar-RevisaoAD.ps1 -SomenteConsulta
```

Esse modo marca o DOCX como sem capturas; ele não é uma revisão visual concluída.
Se não houver Python, os dados JSON e os prints continuam salvos. Pode copiar
a pasta da execução para uma máquina autorizada e montar nela:

```powershell
python -I .\Gerar-RevisaoAD.py 'CAMINHO-REAL\Coleta-Piloto.json'
```

Para remontar uma coleta nova sem consultar novamente o AD:

```powershell
.\Preparar-RevisaoAD.ps1 -ColetaExistente 'CAMINHO-REAL\Coleta-Piloto.json'
```

A planilha Usuarios-AD.xlsx é exclusiva da extração dos usuários do domínio,
com uma única aba, filtros, linhas alternadas e cabeçalho fixo. Contém Grupo,
Login, Nome, EMAIL, Cargo, Departamento, Último logon e Ativo (Sim/Não). A classificação
aparece como badge no canto superior direito. Os demais dados da revisão continuam
no JSON da coleta e nas evidências do documento; não viram abas dessa planilha.
São consultados usuários ativos e desativados, sem filtro Enabled ou Domain Users.
Um membro direto,
aninhado ou por grupo primário de GGS_Suporte_Instalacao_Dominio só é excluído
se não pertencer a nenhum outro GGS_Suporte_*. Quem pertence a outro suporte
entra mesmo que também pertença ao de instalação. Quem não pertence ao de
instalação permanece elegível, inclusive usuários comuns sem grupo de suporte.
As associações a outros suportes também consideram grupos aninhados e primários.
O resumo informa contagens e se o grupo não foi localizado ou a consulta foi parcial.
Não são consultadas senhas, atributos de senha ou arquivos de credenciais.

Essa extração também está incluída no piloto de domínio, com capturas:

```powershell
.\Iniciar-Piloto.cmd -ColetaDominio
```

Para testar a consulta e a planilha no domínio, sem prints:

```powershell
.\Coletar-PilotoAD.ps1 -ColetaDominio -Planejar
```

Os dois comandos salvam a extração no JSON e montam Usuarios-AD.xlsx.
A planilha pode ficar concluída mesmo se uma captura falhar: seu estado é o da
consulta de usuários. O estado da revisão visual permanece separado. Se Python
não estiver disponível, a pendência é gravada em Resumo.txt e no manifesto.
Para gerar só essa planilha de uma coleta existente, sem remontar o DOCX:

```powershell
python -I .\Gerar-RevisaoAD.py 'CAMINHO-REAL\Coleta-Piloto.json' --somente-usuarios
```

O modo piloto pequeno, sem -ColetaDominio, permanece uma amostra de capturas.

O DOCX tem a abertura com título, domínio, responsável pela elaboração e data
de elaboração. A paginação fica no rodapé. Não contém Código, Aprovação, Data Aprovação,
Nº Revisão ou Data Última Revisão.
O layout usa marca no alto à direita, título à esquerda, fonte Arial e uma linha
azul fina. A classificação fica na mesma faixa do responsável e da data, com
rótulo em fonte 9 e valor "Restrita" em fonte 11, sem caixa alta.
"Dados da coleta" vem logo após o título. Sistema (Active Directory) e domínio
aparecem como campos no mesmo padrão dos demais dados, organizados em
duas colunas, com rótulos menores e separadores discretos, sem moldura externa.
O documento usa A4 em retrato. A tabela de abertura e as imagens respeitam a
largura útil da página. A classificação aparece na ficha da primeira
página, em preto; o rodapé repete "Restrita" junto à paginação em fonte 7.
Não há classificação repetida no cabeçalho nem seção
"Escopo e leitura do resultado". O rodapé mantém a identificação e a data de geração.
Os textos do documento e das próximas capturas usam acentuação em português.
Remontar uma coleta preserva os pixels das capturas antigas, inclusive seus textos.
Página e total de páginas usam campos internos do Word. O arquivo não solicita
atualização global de campos ao abrir e não possui vínculos externos.
A data vem do início da coleta; remontar não
troca sua autoria/data. O responsável manual é a identidade Windows/AD real.
A conta do bot é definida localmente por SENTINEL_AD_BOT_ACCOUNT no formato DOMINIO\conta. O modo automático registra autoria do bot somente quando a identidade Windows real coincide com domínio e conta configurados. Sem configuração, mantém a autoria manual real.
O parâmetro -ModoExecucao Mensal exige a configuração e essa identidade real; não atribui autoria do bot a
outro usuário. A identidade real permanece no JSON. Não registra uma tarefa mensal.

As imagens reais são centralizadas, integrais, conferidas pelo SHA quando
disponível e organizadas pelo controle/regional. Listas compartilhadas apontam
para a evidência original. Falhas ou imagens ausentes ficam explícitas.
Cada OU regional tem sua própria seção. O título mostra o caminho das OUs abaixo
da raiz descoberta, por exemplo Estado / Regional, sem usar a primeira regional
como nome de um agrupamento. A regra usa o DN coletado, sem lista fixa de cidades.
As seções seguem a ordem alfabética do caminho, mantendo juntas as regionais de
cada estado. A sequência dos controles dentro de cada regional é preservada.
Quando uma lista de membros é compartilhada, a referência informa o grupo, o item
e a seção de origem; isso não reúne as seções das regionais.
Para grupos de suporte encontrados em mais de uma OU, aparece após a imagem
uma explicação baseada nas regras coletadas: grupo, quantidade de regras e OU
de referência. A presença do grupo não é uma conclusão sobre acesso efetivo
nem uma afirmação de que a delegação seja correta ou incorreta.
Os títulos mostram número, regional, conteúdo e grupo, por exemplo
"12 Rhmed - Usuários (GGS_Suporte_Rhmed)". No bloco geral, mostram o grupo e o
conteúdo. IDs, contagens, nomes dos PNGs e horários
individuais das capturas ficam nos dados técnicos; não viram legendas do DOCX.
O rodapé
mantém "Gerado por GPS - Sentinel - DD/MM/AAAA - HH:MM"; isso não integra o Sentinel.
Documentos-Gerados.json registra nomes, hashes, quantidades e falhas de montagem.
A validação estrutural verifica o ZIP/XML; a conferência visual no Word/Excel
ainda é necessária. Nenhum print é apagado automaticamente neste piloto.

O inventário AD diferencia DC, RODC, servidor membro e candidato não confirmado.
O nome fora do padrão de estação, sozinho, não confirma que o equipamento seja
servidor. Não abre RDP/WinRM e não coleta Users/Administrators locais.
Regionais e grupos de suporte/bloqueio são opcionais. Ausência da estrutura ou
de uma família de grupos não gera falha, seção vazia ou captura de grupo inexistente.
Uma regional sem suporte pode ter só o bloqueio auditado, e vice-versa.
As omissões ficam somente em Execucao.OmissoesOpcionais, no JSON técnico.
Sem nenhum grupo dessas famílias nem GGS_Computadores_Dominio no catálogo, a consulta regional de OUs/ACLs é
dispensada. O bloco padrão e a extração de usuários continuam normalmente.
Falhas reais de consulta, leitura de ACL, expansão de membros e captura continuam
registradas e aparecem nas evidências de falha; não são tratadas como ausência.

### Somente o piloto de capturas

Extraia o ZIP atualizado em uma pasta local autorizada. Para o bloco geral do AD
junto com as regionais:

```powershell
.\Iniciar-Piloto.cmd -ColetaDominio
```

Somente regionais:

```powershell
.\Iniciar-Piloto.cmd -ColetaRegionais
```

Para consultar os dados e estimar as imagens sem abrir janelas ou tirar prints
(pode usar o PowerShell do VSCode):

```powershell
.\Coletar-PilotoAD.ps1 -ColetaDominio -Planejar
```

Troque por `-ColetaRegionais -Planejar` para planejar somente as regionais.
O planejamento salva os dados reais e a estimativa, mas não é evidência visual.
A estimativa usa console com 120 colunas e 50 linhas; o total real pode variar.

## O que coleta

Quando os grupos existem e possuem vínculo com a OU, são coletados até cinco
tipos de evidência por regional:

1. Localização e vínculo do GGS_Suporte_* com a regional.
2. Usuários ativos do suporte (Enabled=True).
3. Permissões delegadas ao suporte na OU de referência.
4. Localização e vínculo do GGS_Bloqueio_* com suas regras Deny.
5. Membros DIRETOS do bloqueio, sem expandir os grupos membros.

Listas longas continuam em outras páginas sem descartar registros. Se um grupo
atende várias regionais, a captura de seus membros é reaproveitada; o JSON indica
a origem em ReutilizadaDe. Cada regional mantém seu contexto de vínculo/permissões.

Os grupos com delegação explícita relevante na OU comum (como o suporte
corporativo) têm localização, membros e permissões coletados uma vez no bloco
"Delegações gerais". Se a mesma lista for usada em outra OU, ela é referenciada.
GGS_Computadores_Dominio é opcional e recebe quatro evidências: localização,
membros diretos, usuários ativos de apoio (com expansão de grupos) e permissões
nos alvos gerais consultados. Membros diretos não são apresentados como bloqueio.

O modo ColetaDominio acrescenta os grupos padrão encontrados por SID: Domain
Admins, Administrators, Account/Server/Backup/Print Operators e, no domínio raiz
da floresta, Schema/Enterprise Admins. Suas permissões são consultadas somente
na raiz do domínio e no objeto do próprio grupo. Seus membros não têm filtro de ativos.

O piloto de capturas isolado não monta DOCX/XLSX; use a revisão acima. Não faz uma auditoria
de todas as ACLs do AD, GPO/SYSVOL, SIDHistory, AdminSDHolder ou florestas externas.
A varredura ampla da versão 1.5 foi substituída pelo escopo regional limitado.

## Como encontra as regionais e os grupos

- Lê a hierarquia das OUs e identifica a estrutura com Grupos, Departamentos e
  Computadores e/ou Computador_Monitoramento como filhos diretos. Esses nomes
  servem à descoberta; suas subpastas não viram alvos de captura de permissões.
- Encontra também regionais dentro de pastas de estado, sem duplicar a regional
  quando existem as duas pastas de computadores.
- Também examina OUs irmãs das unidades reconhecidas, sem exigir a estrutura
  completa. Só entram nas capturas se houver delegação explícita de alteração
  para GGS_Suporte_* ou GGS_Computadores_Dominio, ou Deny de GGS_Bloqueio_*.
  Não presume o vínculo pelo nome da cidade e não percorre suas subpastas.
  Grupos de projeto genéricos e permissões apenas de leitura não qualificam uma
  OU para esse complemento. Domain Admins tem suas permissões registradas nas
  OUs complementares, sem recapturar sua lista de membros.
- A OU comum é consultada uma vez para os grupos delegados gerais. Se não houver
  estrutura regional compatível, a raiz do domínio serve como alvo geral.
  As ACLs são armazenadas em cache inclusive quando falham; a falha é registrada.
- Consulta a ACL da regional e vincula os grupos por localização ou ACE explícita.
- Se faltar suporte/bloqueio, consulta as OUs superiores até o limite comum da
  árvore regional. Essas consultas têm cache e não percorrem departamentos.
- Para suporte na OU superior, exige uma delegação explícita Allow e que o SID do
  grupo apareça herdado na regional. Para bloqueio, identifica a regra explícita
  Deny na OU superior e mostra essa OU como a origem do vínculo.
- Um Deny com herança None na pasta de estado continua sendo apresentado como
  regra daquela pasta; não é transformado em uma ACE direta da regional filha.
- O grupo não é escolhido pelo nome da cidade/estado. Suportes globais herdados
  não geram novas listas em todas as regionais apenas por estarem herdados.
- O prefixo GGS_Bloqueio_* também cobre os nomes existentes com GR no sufixo.

A descoberta complementar cobre OUs irmãs das unidades reconhecidas e os alvos
gerais descritos acima. Não é uma varredura de todas as OUs/grupos privilegiados
do domínio.

## Visão geral das permissões

A revisão completa inclui uma evidência "ACL de <nome da OU>" para cada alvo
geral descoberto. Usa a OU comum da estrutura reconhecida, sem fixar Regionais
ou Galaxia no código. Sem OU comum identificada, usa a raiz do domínio e informa
esse alvo no documento; não apresenta essa raiz como se fosse uma OU regional.
O modo exclusivo ColetaRegionais mantém o escopo reduzido; a visão geral entra
na revisão completa e em ColetaDominio.

Essa visão mostra todas as entradas da DACL lida: principal e SID, permitir/negar,
direitos, herança, permissão específica e aplicação. Inclui leitura, principais
desconhecidos, entradas herdadas e repetidas, sem filtro das famílias GGS.
Não expande os membros de todos os principais apenas por aparecerem nessa lista.
Não consulta SACL de auditoria nem calcula acesso efetivo.

A ACL é lida uma única vez e reaproveitada pelas evidências individuais. Listas
longas ocupam as capturas necessárias, mantendo o alvo e a barra de tarefas real
com data/hora. O JSON registra AlvosVisaoGeralACL. Falha de leitura fica explícita
na coleta e no documento; uma ACL indisponível não é tratada como lista vazia válida.

Localização e delegação não comprovam, sozinhas, acesso efetivo exclusivo. As
imagens mostram o alvo real, a origem e as regras encontradas. Sem grupo vinculado,
aquela família é omitida, sem correspondência manual presumida. Erros reais
permanecem no registro de falhas, mesmo quando não foi possível confirmar o vínculo.

## Apresentação e compactação

Os vínculos aparecem em uma tabela de Campo / Informação. Identidade do grupo,
SID e regional ficam no cabeçalho, repetido em cada imagem.
O vínculo mostra a OU regional identificada por localização/delegação explícita.
Quando não há esse resultado direto, mostra a OU de referência das regras,
mantendo a explicação da origem. A mesma OU não é repetida em outra linha.
Os rótulos Evidencia, SIDGrupo e Regional seguem o verde do cabeçalho. As contagens
Regras no alvo/Regras Deny e o indicador Linhas exibidas não aparecem nos prints;
os respectivos dados e intervalos permanecem no JSON. Os detalhes do bloqueio
(Direitos, Herança, Específica e Aplicação) ficam um abaixo do outro, em branco.

As tabelas de membros preservam Nome, Login, Tipo, Origem, GrupoOrigem, Caminho,
situação e DN abreviado. Quando um campo é igual para toda a lista, ele passa
para o contexto repetido no topo. Nome e Login só compartilham uma coluna quando
são idênticos para todos os membros. Se o pai do DN é comum, aparece uma vez no
topo e cada linha mantém seu RDN, inclusive caracteres escapados.

Nas permissões, principal/SID, alvo e classe ficam no contexto. Allow/Deny,
origem e herança só ficam no topo se forem iguais para todas as regras daquele
conjunto. Cada regra mantém seus direitos, permissão específica e aplicação.
Regras diferentes não são deduplicadas. Valores longos continuam sem truncamento.

Os nomes das permissões vêm dos catálogos Extended-Rights e Schema. Os GUIDs
permanecem no JSON; referências sem nome resolvido continuam identificadas na tela.
Classificação em vermelho, títulos verdes, rótulos ciano e valores brancos.

Enabled é consultado em lote, sem uma consulta por usuário. Suportes expandem
membros aninhados com cache e mantêm somente usuários ativos, preservando as
associações de cada pessoa. No bloqueio, grupos permanecem como membros diretos;
usuários diretos desativados são excluídos. Estados desconhecidos, referências
externas e limite de expansão de 200 grupos geram indicação de incompletude.

## Requisitos e sessão visual

Windows com interface gráfica, Windows PowerShell 5.1, módulo RSAT ActiveDirectory
e conta autorizada para leitura. Não solicita credenciais nem exige elevar toda
a execução. Sem ServidorAD, usa o domínio da sessão. Para outro DC autorizado,
use -ServidorAD com seu nome real. Não percorre outros domínios automaticamente.

O iniciador abre um console clássico próprio. VSCode e Windows Terminal servem
para planejamento, mas não para as capturas deste piloto. Feche previamente
Configurações e dados alheios à auditoria. O bot abre ms-settings:about, posiciona
Sistema > Sobre e o console no maior monitor com barra de tarefas e pede SIM
antes de começar as capturas. Ao terminar, tenta fechar suas próprias janelas.
O posicionamento usa Win+Cima em Sobre e Win+Direita no console, com encaixe nativo
na metade direita e verificação da geometria real e do foco. Não há ajuste
manual como fallback. Se a preparação falhar, o código identifica geometria, janela
Sobre, console ou foco; zero imagens não é anunciado como evidência coletada.

A sessão deve permanecer DESBLOQUEADA, com monitor ativo e data E hora visíveis.
Bloqueio automático ou indisponibilidade do desktop impede capturas válidas.
O pacote não muda a política de bloqueio nem simula atividade para evitá-la.
Não bloqueie/minimize a sessão nem use o desktop durante as fotos.

Perda transitória de foco tem até três tentativas curtas. Mudança de monitor,
barra ausente e outras falhas mantêm sua justificativa, sem mover a captura para
outro monitor silenciosamente. Páginas já capturadas permanecem no resultado se
uma página seguinte falhar. Tentativas e índices ficam registrados no JSON.

Os PS1 não estão assinados. AllSigned exige assinatura corporativa confiável de
todos os scripts usados. Não aplicamos Bypass nem alteramos a política de execução.
Unblock-File não substitui assinatura.

## Saída

```text
%LOCALAPPDATA%\Piloto-AD-V2\data-hora-id\
    Coleta-Piloto.json
    Resumo.txt
    evidencias\*.png
```

Os resultados têm dados REAIS e RESTRITOS. Use pasta autorizada e não os publique
no Git. O coletor não lê arquivos de credenciais, senhas ou SYSVOL. O JSON guarda
registros, horários, imagens/SHA-256, páginas, referências de reaproveitamento e
falhas. Mensagens brutas de exceção não são exportadas.

Falhas isoladas não se tornam listas vazias válidas nem impedem evidências
independentes. O bot tenta capturar uma tela de falhas; se o desktop não permitir,
a justificativa permanece no resultado. Planejamento e ausência de erro não
certificam a visibilidade integral do domínio pela conta utilizada.

## Piloto pequeno

Sem ColetaDominio/ColetaRegionais, o comando abaixo mantém a amostra inicial de
grupos padrão, cinco OUs e três GPOs. TodosPadroes amplia os grupos dessa amostra.
Somente nessa amostra, LimiteOUs/LimiteGPOs controlam os alvos (0 ignora a categoria).

```powershell
.\Iniciar-Piloto.cmd
.\Iniciar-Piloto.cmd -TodosPadroes
```

## Testes finais

Testes de regressão locais, executados na pasta dos scripts:

```powershell
.\Testar-Piloto.ps1
.\Testar-LayoutEvidencia.ps1
.\Testar-DominioTabelas.ps1
.\Testar-Regionais.ps1
.\Testar-ExportacaoAD.ps1
.\Testar-ExportacaoParalela.ps1
python -I .\Testar-RevisaoAD.py
```

Os testes usam objetos fictícios e cmdlets substituídos, sem AD/rede ou GUI.
Cobrem paginação, cores, campos preservados, compactação, grupos compartilhados,
vínculos na OU superior, escopo limitado, retries e registro de capturas parciais.
Não fabricam screenshots. A versão nova ainda precisa de uma coleta real para
conferir o resultado visual e os vínculos no estado atual do domínio.
