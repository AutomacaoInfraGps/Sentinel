# Coletor AD V2

Coleta de leitura em um domínio por execução, com prints reais do PowerShell,
Sistema > Sobre e relógio da barra de tarefas. A montagem usa os registros e
imagens preservados para gerar DOCX e XLSX; não fabrica telas a partir de logs.

A integração com o Sentinel está descrita em [AD-V2](../../AD-V2.md).

## Requisitos

- Windows com desktop acessível, Windows PowerShell 5.1 e RSAT/ActiveDirectory.
- Conta autorizada a consultar os objetos e as ACLs do escopo, sem elevar toda a execução.
- Python 3.10+ para montar documentos; não requer Word, Excel ou bibliotecas adicionais.
- Pacote completo, incluindo a pasta `assets` com logo e catálogo de nomes de permissões.
- Scripts permitidos pela política corporativa. AllSigned exige assinatura confiável;
  o pacote não aplica Bypass, altera GPO ou instala dependências.

O iniciador abre um console clássico próprio. VSCode e Windows Terminal servem
para consulta/planejamento, não para as fotos deste coletor. Na operação manual,
mantenha a sessão desbloqueada e o RDP sem minimizar; não use o desktop durante
as capturas. Feche previamente Configurações e dados alheios à auditoria.

## Consultar apenas os servidores locais

```powershell
.\Coletar-ServidoresLocais.ps1
```

Consulta o inventário do AD e, por WinRM/Kerberos, usuários locais e membros
diretos de Administradores de todos os servidores membros ativos identificados.
Não consulta usuários do domínio, não abre janelas nem gera prints ou DOCX/XLSX.
Usa a conta Windows atual; não precisa de Python. GroupPolicy atende somente à
verificação informativa de cobertura e sua ausência não bloqueia o WinRM.

No próprio coletor a consulta é local, sem WinRM para si mesmo. Se a leitura
de Administradores falhar, uma consulta alternativa via ADSI preserva os membros
identificados e os SIDs sem nome. Estes aparecem como `Membro não identificado`
e geram aviso com o SID, sem serem classificados automaticamente como excluídos.
Entradas ilegíveis mantêm o bloco parcial, com os demais retornos preservados.

Cada servidor informa somente o IPv4 de origem escolhido pela rota ao coletor.
Interfaces virtuais são aceitas. A seleção usa socket UDP sem enviar/receber
datagramas e sem consultar CIM; loopback e endereços automáticos são descartados.
Não enumera os endereços secundários das interfaces. Sem uma origem única confirmada,
o IP fica não confirmado com aviso, sem impedir a consulta das contas.

Os resultados ficam em `%LOCALAPPDATA%\Revisao-ServidoresLocais\DATA-HORA-ID\`:
JSON completo, resumo, CSVs de servidores/usuários/administradores/avisos e
manifesto de hashes. Falha de consulta não aparece como contagem zero válida.
O inventário inclui os DCs e candidatos para conferência, mas eles não são
consultados. O comando retorna código 2 em caso de falhas, avisos ou ausência
de alvos elegíveis; isso não impede a gravação dos retornos disponíveis.
Use `-PastaSaida` para escolher uma raiz autorizada e `-ServidorAD` para indicar
o DC. Não compartilhe os resultados sem tratar os dados restritos.

## Executar a revisão completa

Na pasta extraída, em máquina autorizada do domínio:

```powershell
.\Iniciar-RevisaoAD.cmd -ModoExecucao Manual
```

Sem `-ServidorAD`, o domínio é descoberto pelo contexto Windows. Para indicar DC
e destino, use os parâmetros `-ServidorAD 'dc.exemplo.invalid'` e
`-PastaSaida 'C:\Coletas\AD'`. Não há descoberta automática de outras florestas.

A preparação visual segue automaticamente, sem pedir confirmação por teclado.
As validações de sessão, posicionamento e visibilidade continuam obrigatórias;
se falharem, a coleta registra a pendência em vez de produzir evidência inválida.
Uma falha de foco ao abrir Sistema > Sobre ou posicionar o console é tentada
novamente até cinco vezes, com pausa curta, antes de interromper a preparação.
Antes de salvar cada imagem, o coletor confirma os limites do console. Se ele
estiver deslocado, reposiciona e redesenha a página, com limite de três tentativas.
Se a área útil mudar e invalidar a paginação, registra falha em vez de aceitar o corte.

A consulta mínima de usuários prepara as evidências. Quando ela termina, outro
PowerShell minimizado inicia a consulta completa do XLSX, com a mesma conta e
DC, enquanto o console principal captura o AD. No SENTINEL, as demais áreas
podem usar a tela sequencialmente após as fotos do AD, sem aguardar o XLSX.
O lote só termina depois das duas frentes; falha da planilha não repete fotos
preservadas. As consultas não formam um snapshot transacional do diretório.

### Coletar agora e montar depois

```powershell
.\Iniciar-RevisaoAD.cmd -SomenteColeta
```

Consulta e captura sem exigir Python na máquina de coleta. Copie a pasta
completa da execução para uma máquina autorizada e monte sem consultar o AD:

```powershell
python -I .\Gerar-RevisaoAD.py 'CAMINHO-REAL\Coleta-Piloto.json'
```

Alternativa de remontagem pelo iniciador:

```powershell
.\Preparar-RevisaoAD.ps1 -ColetaExistente 'CAMINHO-REAL\Coleta-Piloto.json'
```

Somente a planilha de uma coleta existente:

```powershell
python -I .\Gerar-RevisaoAD.py 'CAMINHO-REAL\Coleta-Piloto.json' --somente-usuarios
```

Não combine `-SomenteColeta` com `-SomenteConsulta` ou `-ColetaExistente`.
Planejamento e consulta sem prints não equivalem a revisão visual concluída.

## Escopo e descoberta

| Bloco | Conteúdo |
| --- | --- |
| Grupos administrativos | Descobertos por SID; membros sem filtro de ativos e permissões na raiz do domínio/no grupo |
| Suporte regional | Localização, vínculo, usuários ativos de grupos aninhados e delegações |
| Bloqueio regional | Origem das regras Deny e membros diretos; não expande os grupos membros |
| Delegações gerais | Grupos com delegação relevante na OU comum; listas compartilhadas são referenciadas |
| Grupo de computadores do domínio | Quando existir: localização, grupos membros diretos, usuários ativos expandidos e permissões |
| Visão geral da ACL | Todas as entradas da DACL nos alvos gerais descobertos, incluindo leitura, Deny e principais desconhecidos |

A descoberta reconhece OUs com Grupos, Departamentos e Computadores e/ou
Computador_Monitoramento, inclusive sob estados. Examina também OUs irmãs com
delegação explícita relevante, sem presumir vínculo pelo nome da cidade.
Consulta OUs superiores até o limite comum, com cache; não percorre
departamentos para transformar suas subpastas em novos alvos.

Suporte vindo de OU superior exige delegação Allow explícita e SID herdado na
regional; bloqueio mantém a origem real do Deny. Famílias ausentes são opcionais:
não geram captura fictícia ou seção vazia. As omissões ficam no JSON.
Sem estrutura regional, os alvos gerais podem usar a raiz do domínio, identificada
como tal. Isso não é uma varredura de todas as OUs ou de todo grupo privilegiado.

Usuários de suporte são deduplicados por identidade, preservando as associações.
Referências externas, estado desconhecido ou limite de expansão de 200 grupos
marcam incompletude. Nos bloqueios, usuários diretos desativados são excluídos.

O bloco visual consulta contas locais e Administradores dos servidores membros
ativos, por WinRM/Kerberos, sem RDP nos destinos. Falha da GPO não impede a
tentativa; detalhes e limites estão em [AD V2](../../AD-V2.md). Essa integração
ainda requer homologação completa no Rigel.

Não coleta SACL, SYSVOL ou SIDHistory; não calcula
acesso efetivo nem audita florestas externas. O inventário AD é dado técnico:
nomes fora do padrão não confirmam que um equipamento seja servidor.

## Documentos e rastreabilidade

- **DOCX:** A4 em retrato, logo incorporada, abertura com autoria, coletor/DC,
  horários da coleta, classificação Restrita e paginação no rodapé.
- **Evidências:** PNGs integrais, com compactação sem perda; listas longas
  continuam sem truncamento. Referências internas levam à evidência reaproveitada.
- **Organização:** seções pelo caminho de OU, em ordem alfabética; explicações de
  grupos compartilhados usam as ACLs coletadas, sem concluir acesso efetivo.
- **Permissões:** nomes consultados em Extended-Rights e Schema, com catálogo
  padrão para referências conhecidas. GUID desconhecido não é omitido ou
  identificado por semelhança.
- **XLSX:** uma linha por usuário, ativos e desativados; Grupo, Login, Nome,
  Email, Cargo, Departamento, Último logon aproximado e Ativo.
- **Integridade:** hashes conferem arquivos contra referências confiáveis; não
  são assinatura digital nem carimbo independente de tempo.

O XLSX inclui vínculos diretos, aninhados e primários no catálogo visível.
A coluna Grupo apresenta os grupos administrativos selecionados e GGS_Suporte_*,
sem listar indiscriminadamente todos os grupos do AD. Instalação_Dominio fica
fora dessa coluna. A conta só é excluída da extração por esse vínculo quando
não pertence a outro suporte; o JSON preserva os dados e o resumo da seleção.
Domain Users só aparece com associação confirmada e sem outro grupo selecionado.
Valores originais permanecem no JSON, mesmo quando a planilha abrevia cargo e
departamento. Não há classificação CLT/Terceiro/Genérico sem fonte confirmada.

## Identidade mensal e sessão visual

A autoria usa a identidade Windows real, não o usuário conectado ao front.
`SENTINEL_AD_BOT_ACCOUNT` identifica localmente a conta do bot; não contém senha,
não autentica e não concede privilégios. No modo Mensal, ela deve coincidir com
a identidade do processo. Configurar essa variável não cria uma tarefa agendada.

O coletor posiciona Sobre com Win+Cima e o console com Win+Direita, validando
geometria e foco. Não há ajuste manual como fallback. Bloqueio, barra ausente,
desktop indisponível e falhas de preparação impedem a captura e ficam registradas.
Perda transitória de foco tem até três tentativas curtas; páginas anteriores
permanecem salvas se uma captura seguinte falhar. Zero imagens não significa sucesso.

O coletor de produção não mantém atividade sintética nem desbloqueia sessões.

## Resultados e falhas

A saída padrão é `%LOCALAPPDATA%\Piloto-AD-V2\DATA-HORA-ID\`, ou `PastaSaida`:

| Arquivo/pasta | Finalidade |
| --- | --- |
| `Coleta-Piloto.json` | Registros, metadados, referências, falhas e hashes das capturas |
| `evidencias\*.png` | Prints originais |
| `Resumo.txt` | Estado da coleta e da montagem |
| `Revisao-Acessos-AD.docx` e `Usuarios-AD.xlsx` | Documentos finais selecionados |
| `Documentos-Gerados.json` | Manifesto da geração |

Falhas de inicialização ficam em `inicializacao\*.log` sob a raiz de saída.
Se a política impedir o próprio script de iniciar, ele não consegue criar esse
log. Mensagens brutas de exceção não são exportadas pelo coletor.

Falha de consulta não vira lista vazia válida. Fechar janelas depois de salvar
as evidências pode gerar aviso separado; não invalida, por si só, a coleta.
A montagem e a validação ainda precisam concluir. O piloto não apaga prints
automaticamente; no SENTINEL, a limpeza segue a configuração após sucesso do lote.
Dados temporários da consulta XLSX são removidos ao finalizar; uma interrupção
abrupta pode deixá-los na pasta restrita da execução.

Todos os resultados são restritos: não publicar no Git, não misturar execuções
e não compartilhar o desktop com informações alheias à auditoria.

## Testes de regressão

Na pasta dos scripts:

```powershell
.\Testar-Piloto.ps1
.\Testar-LayoutEvidencia.ps1
.\Testar-DominioTabelas.ps1
.\Testar-Regionais.ps1
.\Testar-ServidoresLocais.ps1
.\Testar-ExportacaoAD.ps1
.\Testar-ExportacaoParalela.ps1
python -I .\Testar-RevisaoAD.py
```

Usam dados fictícios, sem coleta no AD ou screenshots fabricados. A conferência
visual e a homologação da sessão no servidor são verificações separadas.

## Futuras melhorias

Homologar a execução mensal sem login manual com sessão gerenciada pelo Power
Automate, preservando a coleta por prints. A integração ainda não está implantada
e depende de aprovação de acessos, licenciamento e testes no servidor.
