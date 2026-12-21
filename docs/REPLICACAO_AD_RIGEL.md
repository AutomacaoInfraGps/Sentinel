# Teste de Replicação AD no Rigel

A integração ao serviço está descrita em [REPLICACAO_AD_INTEGRACAO.md](REPLICACAO_AD_INTEGRACAO.md).
O coletor agora inclui o resumo do repadmin no mesmo snapshot; a distribuição
local mais recente foi aprovada em 36 testes e 64 cenários. As conferências
de coletas anteriores abaixo preservam os resultados comprovados de cada versão.

## Bateria completa em uma execução

Extraia o pacote em uma pasta nova e abra **VALIDAR-TUDO.cmd** com a conta
de serviço. Retorne apenas **validacao-replicacao-ad-<data>.json** da mesma
pasta. O iniciador executa a bateria de regressão em dados simulados, confere
manifesto e requisitos e, se esses controles passarem, realiza uma única
coleta real do domínio. As simulações usam diretórios temporários e portas
locais, sem alterar servidores, permissões ou configurações do domínio.

O arquivo consolida resultados de cada teste e cenário, tempos e limites por
etapa da coleta real, consultas puladas e seus motivos, operações mais lentas,
dados de todos os DCs e verificação das regras de execução. Erros de uma etapa
não apagam os resultados dos testes já concluídos. Não é necessário executar
COLETAR-JSON.cmd separadamente.

A bateria cobre DNS indisponível, ausência de resposta, ping bloqueado com
serviço acessível, resposta apenas em SMB, portas ADWS/LDAP/SMB fechadas,
compartilhamentos lentos, timeout e falha de processo em todas as etapas,
recusa de acesso, evidências escapadas na tela, falhas/fila positivas, respostas
inválidas, amostras NTP com erro e código de saída zero, concorrência, limite
global, preservação do último resultado e repasse de dados Python/PowerShell.
Inclui processos PowerShell reais com timeout controlado e sockets locais com
portas aberta e fechada. O próprio verificador também tem testes de detecção
de violações e integridade dos arquivos.

O campo `validation.state` resume a bateria. Uma coleta pode ser parcial e
passar na validação das regras quando os alvos indisponíveis forem tratados
corretamente. As falhas do ambiente continuam registradas na coleta.

A distribuição foi conferida localmente em 15/12/2026: 27 testes portáteis,
cobrindo 55 cenários, sem testes ignorados, com manifesto e requisitos
aprovados. A suíte local ampliada do projeto passou em 40 testes. A execução
local do pacote usou `--local-only`, sem realizar a coleta do domínio.

### Bateria completa aprovada no Rigel em 15/12/2026

Relatório `validacao-replicacao-ad-20261215-161931-531490.json`, entre
16h09min38s e 16h19min31s (Brasília). A bateria completa levou 9min53s;
a coleta real levou 9min35s. Aprovados 27 testes com 55 cenários, sem casos
ignorados. Manifesto, requisitos e auditoria da coleta aprovados, sem violações.

Inventariados 35 DCs; falhas/fila consultadas em 31, todos com zero falhas e
fila zero. Diagnósticos aprovados em 32 DCs. Nenhuma recusa de acesso nas 168
etapas executadas. As cinco amostras NTP do PDC responderam, entre
aproximadamente -1,6 e -5,8 ms.

Grumium permaneceu sem resolução DNS. Menkar teve falhas/fila puladas por
ADWS fechado, mantendo DCDiag. Markeb e Sadr tiveram falhas/fila e DCDiag
pulados por ADWS/LDAP indisponíveis; compartilharam apenas resposta TCP 445.
Os acessos aos compartilhamentos atingiram o limite de 8s (8,14s e 8,19s,
incluindo encerramento), preservando os demais testes. A infraestrutura total
desses alvos ficou em 16,07s e 15,91s, contra cerca de 51s na coleta anterior.
A coleta permaneceu parcial pelas lacunas desses quatro controladores.

Esta validação comprova o funcionamento do pacote no Rigel. O agendamento
automático e a integração à execução oficial do Sentinel ainda não foram
implantados.

Para validar a bateria localmente sem consultar o domínio, use o Python do
Sentinel com `-B -m scripts.replicacao.validate_rigel --local-only` na pasta
do pacote. Essa modalidade não valida conectividade com os DCs.

## Teste com abertura da tela

1. Copie output/replicacao-rigel/Sentinel-Replicacao-Rigel.zip para o Rigel e extraia em uma pasta nova.
2. Abra INICIAR-TESTE.cmd.
3. Aguarde a abertura do navegador e clique no nome do controlador para expandir os detalhes.

O pacote usa a conta Windows atual e localiza o Python nos ambientes virtuais de C:\Automacao. A coleta descobre todos os controladores de galaxia.local, consulta cada um e mostra as etapas na janela do teste. O limite global é de trinta minutos.

O resultado fica em instance/replication-ad/report.json e é copiado para report.json na pasta do iniciador ao encerrar a coleta. A interface local usa uma porta disponível em 127.0.0.1. O botão Recarregar resultado relê o arquivo. Para coletar novamente, feche a janela do teste e abra o iniciador.

A coleta consulta inventário, FSMO, falhas ativas, fila, conectividade e os testes Connectivity, Advertising, KnowsOfRoleHolders e RidManager (no responsável RID). Consulta também o desvio de horário do PDC com stripchart. Parceiros, partições, DCDiag Services, SysVolCheck, Replications e NetLogons e w32tm /query /status foram excluídos. Os logs guardam as seções dos testes executados. O indicador geral usa falhas ativas e fila; não mede atraso desde o último sucesso. Uma falha conserva o último resultado disponível com sua data original.

## Nova coleta com escopo reduzido

Extraia o pacote atualizado em uma pasta nova no Rigel. Abra `COLETAR-JSON.cmd` com a conta de serviço, usando o mesmo procedimento dos testes anteriores. O JSON `replicacao-ad-<data>.json` será salvo ao lado do iniciador. A cobertura passa a contar os DCs com consultas de falhas e fila concluídas. Relatórios anteriores continuam legíveis. O agendamento automático ainda não foi configurado.

### Verificação prévia de disponibilidade

A sondagem inicial tem processo separado e limite de dez segundos, incluindo
DNS, ping e TCP 53, 88, 135, 389, 445, 636, 9389 e 3268 (para Global Catalog).
Se atingir esse limite ou falhar, a coleta
registra disponibilidade inconclusiva e pula as consultas demoradas desse alvo.
O processo da sondagem é encerrado pelo coletor, inclusive seus descendentes.
As sondagens TCP ocorrem em paralelo, com espera de até dois segundos para o conjunto. Ping
sem resposta não impede a coleta quando alguma dessas portas responde.

Sem resolução DNS ou sem resposta tanto no ping quanto nas portas, as consultas
de falhas, fila, DCDiag e horário desse alvo são puladas. O motivo é preservado
como indisponibilidade a partir do Rigel; isso não comprova que o servidor está
desligado. Os demais controladores continuam sendo consultados.

Quando o alvo responde, a porta ADWS 9389 fechada impede apenas as consultas
ADWS (consulta AD, falhas e fila). LDAP 389 fechado impede DCDiag; SMB 445
fechado impede as consultas aos compartilhamentos. Os outros testes continuam.
Os testes TCP já realizados são reutilizados no card de conectividade e
repassados à etapa de infraestrutura, sem repetir as sondagens iniciais. Uma
falha posterior em AD/SMB preserva os resultados independentes da sondagem.
SYSVOL e NETLOGON são consultados em processo separado com limite de oito
segundos para o conjunto. Se o acesso SMB não terminar, apenas esses dois
resultados ficam inconclusivos; portas, DNS e outros testes são preservados.

Mesmo com todos os alvos indisponíveis, uma sondagem concluída publica um
relatório parcial com esses motivos, sem apresentar dados antigos como atuais.
O limite global e a proteção contra coletas simultâneas permanecem ativos.
Implementação validada localmente; duração real depende de nova coleta no Rigel.

### Conferência da coleta das 15h38 em 15/12/2026

O relatório `replicacao-ad-20261215-153813-299.json` levou 11min02s, com 35 DCs
e cobertura de falhas/fila em 31, todos sem falhas ativas e com fila zero.
Grumium foi pulado por DNS e Menkar teve falhas/fila puladas por ADWS fechado,
mantendo DCDiag. Nenhuma recusa de acesso foi registrada. As cinco amostras
de horário do PDC responderam, entre aproximadamente -1,7 e -2,0 ms.

Markeb e Sadr ainda atingiram o timeout de 45s na infraestrutura, seguido de
45s em replicação e cerca de 27s em DCDiag. Esse resultado motivou o isolamento
da sondagem em processo com limite próprio de 10s e a interrupção das consultas
seguintes quando a sondagem não conclui. A correção foi validada localmente,
incluindo timeout da sondagem; o novo tempo ainda depende de execução no Rigel.

### Conferência da coleta das 15h53 em 15/12/2026

O relatório `replicacao-ad-20261215-155348-471.json` levou 9min51s, com 35 DCs,
cobertura de falhas/fila em 31 (todos sem falhas e com fila zero) e diagnósticos
aprovados em 32. Nenhuma recusa de acesso registrada. O horário do PDC retornou
quatro amostras e um erro 0x80072733, mantendo a medição parcial.

Markeb e Sadr tiveram falhas/fila e DCDiag pulados corretamente. Ambos
responderam ao TCP 445, embora ping, RPC, LDAP e ADWS não respondessem.
A infraestrutura ainda levou cerca de 51s por alvo, com timeout de 45s após
a sondagem. Foram isolados os acessos a compartilhamentos com limite de 8s,
e todas as sondagens TCP foram concentradas na etapa paralela limitada a 10s.
Validada localmente a continuidade das demais consultas após timeout dos
compartilhamentos e a preservação dos resultados de conectividade, em 28 testes.
O tempo dessa última correção ainda não foi medido no Rigel.

## Gerar o pacote

Na raiz do workspace, execute com o Python do Sentinel.

.\venv\Scripts\python.exe -B -m tools.manual.build_replication_rigel_package

A distribuição usa uma lista explícita de código e um manifesto SHA-256.

## Coleta reduzida conferida em 15/12/2026

Relatório `replicacao-ad-20261215-151402-039.json`, executado no Rigel entre
15h02min22s e 15h14min01s (Brasília). Duração de 11min39s, redução de 45,8%
em relação à coleta da manhã (21min30s), com inventário diferente: 35 DCs
em vez de 34, incluindo Grumium. O comparativo é observacional.

Falhas e fila concluídas em 31 DCs, todos sem falhas ativas e com fila zero.
DCDiag aprovado em 32 DCs. Nenhuma recusa de acesso registrada. Confirmada
ausência de parceiros, partições e testes administrativos restritos no novo
escopo. JSON validado pelo leitor e renderizado localmente com os 35 DCs.

Grumium não resolveu no DNS; Markeb e Sadr atingiram timeout e o DCDiag
registrou ausência de resposta. Menkar respondeu aos diagnósticos, mas
falhou na consulta AD e na conexão TCP 9389. Phecda respondeu normalmente.
A coleta permaneceu parcial por essas lacunas. O stripchart do PDC retornou
quatro amostras entre aproximadamente -1,8 e -8,5 ms e uma amostra com erro
0x80072733, portanto a medição de horário também foi parcial.

## Coleta completa conferida em 11/12/2026

Execução no Rigel entre 11h27min43s e 11h50min07s, horário de Brasília.
Duração total de 22min24s. Descobertos 34 controladores, com consulta de parceiros
concluída em 30. As 99 relações retornaram código zero e zero falhas consecutivas.
Nesses 30 DCs, a consulta de falhas ativas retornou lista vazia e a fila retornou
zero. O maior tempo desde o último sucesso, calculado no momento de cada consulta,
foi de 0,87 hora.

Markeb, Phecda e Sadr atingiram o limite de 45 segundos nas etapas de replicação
e infraestrutura. O relatório não confirma a causa desses timeouts.
Menkar respondeu a DNS, ping e compartilhamentos, com falha no teste TCP 9389 e
nas consultas ADWS.

O DCDiag consumiu 11min07s e registrou recusas de acesso em 30 DCs. Nos três DCs
com timeout de replicação, seu resultado foi inconclusivo. No Sirius, o teste
Advertising registrou erro 1722 durante DsGetDcName, incluindo falha na comunicação
com o pipe NETLOGON. Essa ocorrência exige reconferência específica.

A consulta administrativa de horário do PDC retornou acesso negado. O stripchart
retornou quatro amostras entre aproximadamente -1,8 ms e -7,6 ms e uma amostra com
erro 0x80072733. O código de saída geral foi zero, apesar dessa amostra com erro.
Esse resultado deve ser interpretado como medição parcial.

A publicação, a continuidade após falhas de DCs e a cobertura parcial foram
comprovadas nesta execução. Frequência automática ainda depende da decisão sobre
o custo dos diagnósticos administrativos e da reconferência dos DCs inconclusivos.
