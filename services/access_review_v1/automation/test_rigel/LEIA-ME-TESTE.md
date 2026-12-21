# Homologação isolada no Rigel

Extraia o conteúdo em **C:\testes**, preservando `.credentials`, `instance` e
`resultados-teste`. Nunca atualizar C:\Automacao com este pacote. Somente seu
executável Python é reutilizado; código e dados dos roteiros ficam em C:\testes.
O pacote não contém credenciais ou evidências reais. SHA-256 confere integridade,
não constitui assinatura digital.

Use PowerShell elevado da ContaADM. A ContaServiço da conexão PAD permanece
separada. O cofre da URL pertence à conta Windows do despachante; o acesso AD
precisa estar preparado na ContaServiço. O acesso AD é separado por SID em
`.credentials/access-review-ad/<SID>/secrets.json`; cadastros AD antigos no cofre
compartilhado precisam ser refeitos. Cada conta cadastra seu próprio acesso,
sem copiar cofres entre identidades. Não compartilhar `.credentials` ou a URL assinada.

## Mensal e manual no mesmo desktop flow

Criar no desktop a entrada de texto **Origem**, com padrão **Manual**. Manter a
entrada **ExecutionId**. Na ação Executar aplicativo, acrescentar `-Origem "%Origem%"`:

```text
-NoLogo -NoProfile -File "C:\testes\Testar-Integracao.ps1" -Acao ExecutarPAD -ExecutionId "%ExecutionId%" -Origem "%Origem%"
```

O cloud HTTP atual passa **Origem = Manual** e mantém o ExecutionId recebido.
A origem não deve vir do JSON da URL. Criar um cloud de recorrência mensal:
dia 1, 06h, fuso Brasília; **Compor** com `guid()` uma vez; chamar o mesmo desktop
não assistido com **Origem = Mensal** e **ExecutionId = saída do Compor**.
A mensal reserva a execução localmente, usa autoria Sentinel e não lê a URL SAS.
Seu escopo segue as áreas habilitadas em `config/auditorias.json`. No pacote de
homologação AD, mantenha apenas `windows`; a instalação completa pode habilitar
também `linux`, `admanager` e `firewalls`, com modelos, configurações e cofres
web preparados na ContaServiço. Os roteiros de evidência deste pacote continuam
específicos do AD; não homologam por si só os demais sistemas.
Se houver revisão ativa, retorna ocupado sem iniciar outra coleta.
Não alterar a conexão técnica nem cadastrar a URL no código do fluxo.

Manuais ficam bloqueadas a partir das 04h30 do dia 1. A mensal ativa mantém
o bloqueio; se não iniciar até 06h30, novas manuais são liberadas. A API e o banco
aplicam a regra independentemente da página estar aberta. O watchdog limita
manuais anteriores para deixar margem de encerramento antes das 06h.

Documentos mensais: `instance/access_review/dados/documentos/<ano>/<mês>/<sistema>/Sistema_RevisaoMensal_AAAAMMDD.docx`
(Jan–Dez; sistemas Servidores Windows, Linux, Firewall e ADManager; Windows também pode gerar XLSX).
Manuais: `.../RevisoesManuais/ID_AAAAMMDD_HHMM.zip`, com os nomes dos sistemas dentro do ZIP.
Índices, coletas e recuperação ficam em diretórios curtos de `runtime`. As mensais são preservadas;
manuais encerradas expiram em 45 dias. A manutenção diária remove também histórico,
logs por execução e recuperação dessas manuais, sem tocar em contas ou credenciais.
Documentos antigos só são reorganizados quando a origem puder ser comprovada;
os demais permanecem legíveis e não são excluídos por inferência.

## Painel mínimo — front até a coleta real

Não instala outro Sentinel. Usa o mesmo banco/cofre do pacote e o fluxo PAD acima,
com autoria da conta Windows que abre o painel (não há login corporativo neste teste).

```powershell
Set-Location C:\testes
.\Testar-Integracao.ps1 -Acao Painel
```

No navegador do Rigel, abrir http://127.0.0.1:5099/revisao-acessos. Selecionar
somente Servidores Windows, revisão completa e ambos os documentos. Iniciar uma
única revisão; acompanhar progresso e solicitante, atualizar a página e conferir
bloqueio de nova solicitação. Ao terminar, baixar os documentos pelo painel.
Relatório em `resultados-teste/front-<ID>/Resultado-Front.json`; log técnico na
mesma pasta, log da coleta em `instance/access_review/runtime/automate-<ID>.log`.
O relatório confere a autoria manual e o horário da coleta no DOCX, PNGs e documentos.
Alertas conhecidos não aprovam a revisão mesmo quando os artefatos estão válidos.

O painel precisa continuar executando até o fim. Ctrl+C o encerra, mas não cancela
automaticamente uma coleta já aceita pelo PAD. Para interromper, usar o botão de
parar no painel e aguardar a confirmação. Não repetir acionamento de resultado incerto.
Deixar uma vaga RDP livre para a ContaServiço; este roteiro não envia avisos nem
desconecta colaboradores. O acesso fica restrito ao próprio Rigel, sem abrir firewall.
O processo usa a conta ADM que já cadastrou a URL no cofre; produção não é carregada.

O supervisor roda em processo separado do painel/coletor. Limites padrão: 10 minutos
para o PAD consumir a reserva, 1 hora para a execução inteira e 60 segundos para
encerrar cooperativamente após cancelar. No último prazo, tenta finalizar somente
o executor identificado por PID, nascimento e ID de execução, e seus descendentes.
A reserva só é liberada após confirmar o término. Acesso negado mantém o bloqueio
e informa intervenção necessária; não encerra o Sentinel, RDP ou outras sessões.
`automate_execution_timeout_seconds` e `automate_stop_grace_seconds`, em
`instance/access_review/config/auditorias.json`, ajustam os dois últimos limites.
Diagnóstico: `instance/access_review/runtime/watchdog-<ID>.log` e `.json`.
Cancelamento confirmado aparece como Cancelada; parada inesperada como Interrompida.
No cancelamento cooperativo, o PAD recebe 0 (encerramento previsto), sem aprovar a revisão.
Cancelar na nuvem não é confirmação de que o aplicativo local parou: o painel acompanha
o processo real. Conferir Padrão assíncrono na ação cloud que chama o desktop flow.

## Roteiro 1 — integração completa

No fluxo HTTP de teste, responder 202 e chamar PAD não assistido. Passar o
`execution_id` do gatilho à entrada textual `ExecutionId` do desktop.

Na ação Executar aplicativo do desktop:

- Aplicativo: `C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe`.
- Argumentos: `-NoLogo -NoProfile -File "C:\testes\Testar-Integracao.ps1" -Acao ExecutarPAD -ExecutionId "%ExecutionId%"`.
- Pasta C:\testes, minimizado, aguardar conclusão, limite 0.
- Código 0 ou 2: concluir normalmente; outros códigos: encerrar com erro.

```powershell
Set-Location C:\testes
.\Testar-Integracao.ps1 -Acao Iniciar
```

Cria reserva, chama a URL pelo cofre, acompanha o executor e testa concorrência.
Confere PNGs, hashes, DOCX/XLSX, autoria e horário no rodapé, sem script de mouse.
Não clicar Testar na nuvem. Se sua conexão ocupar a segunda vaga, desconectar
RDP sem logoff para o processo continuar. Não envia avisos de desconexão.
Resultado: `resultados-teste/integrado-<ID>/Resultado-Integrado.json` e logs.
A revisão pode continuar não aprovada por pendências; inspeção visual é manual.
Já homologado; repetir somente se uma alteração justificar nova coleta longa.

## Roteiro 2 — consentimento com alvo único

Combinar com dois participantes e manter suas conexões RDP ativas; a ContaServiço
não participa. Substituir os nomes de exemplo:

```powershell
.\Testar-Integracao.ps1 -Acao Sessoes -Participantes 'DOMINIO\participante1','DOMINIO\participante2' -Desconectar 'DOMINIO\participante1'
```

Um escolhe Não e outro deixa expirar em 90 segundos, em qualquer ordem. Essa
fase nunca desconecta sessões. Depois, o alvo autoriza com Sim e o observador
confirma um aviso que informa que sua conexão está protegida. Somente o alvo
pode ser desconectado após três minutos, sem logoff. Não há HTTP, AD ou GPO.

Para executar somente a segunda fase:

```powershell
.\Testar-Integracao.ps1 -Acao SessoesEtapa2 -Participantes 'DOMINIO\participante1','DOMINIO\participante2' -Desconectar 'DOMINIO\participante1'
```

Resultado: `resultados-teste/sessoes-<ID>/Resultado-Sessoes.json`. Fase pulada
consta como NOT_RUN. O teste de alvo único já foi homologado.

## Roteiro 3 — segurança e recuperação

Sem repetir coleta longa, com participantes combinados e conectados:

```powershell
.\Testar-Integracao.ps1 -Acao Seguranca -Participantes 'DOMINIO\participante1','DOMINIO\participante2' -Desconectar 'DOMINIO\participante1'
```

Executa regressões sintéticas de reservas inválidas/canceladas/expiradas/repetidas,
falha HTTP, cofre, mensagens e concorrência. Não usa credenciais reais ou HTTP/AD
real nessa parte. Depois testa WTS: um escolhe Não e outro aguarda 90 segundos;
por fim, somente o alvo recebe a simulação de cancelamento. Ele escolhe Sim e
o timer é armado e cancelado automaticamente antes do prazo.
**Nenhuma desconexão real é permitida nesse roteiro.** Desconectar identifica
somente o alvo da simulação. Sem participantes, roda apenas a parte sintética,
registrando WTS como NOT_RUN. Resultado em
`resultados-teste/seguranca-<ID>/Resultado-Seguranca.json` e `Regressoes.log`.
O relatório separa simulações da validação nativa; não comprova uma interrupção
real da Microsoft nem autenticação do front.

Se o Windows não devolver o resultado do aviso, o executor encerra somente o
processo auxiliar após 98 segundos. Comprovados 90 segundos de espera nativa,
a ausência de resposta não autoriza desconexão e o teste segue para cancelamento.
O relatório distingue timeout nativo de expiração pelo executor; neste último
caso, mesmo com as verificações seguintes aprovadas, retorna código 2 (alerta),
sem declarar a API nativa homologada. Um Sim recebido após 90 segundos é recusado.
Mensagens dos testes sintéticos ficam em `Regressoes.log`, separadas das etapas reais.

## Operação

Ctrl+C cancela os timers. Pergunta já aberta pode ficar visível até expirar;
ela não desconecta por conta própria. Não repetir HTTP de resultado incerto:
conferir o fluxo e a reserva antes de cancelar ou tentar novamente.
Códigos da coleta: 0 sucesso ou cancelamento cooperativo confirmado, 2 documentos
com alertas, 3 ocupado, 1 falha impeditiva/interrupção inesperada.
Os diagnósticos antigos de desktop podem usar 2 para diagnóstico reprovado.
Ferramentas auxiliares continuam disponíveis em Testar-Rigel.ps1 e
configure_automate, sem serem obrigatórias quando o ambiente já está preparado.
