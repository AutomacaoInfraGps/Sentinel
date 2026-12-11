# AlertAD V2 — Redesenho de coleta, detecção e recuperação

Data: 02/12/2026.

**Arquitetura alvo, ainda não homologada. Núcleo inicial implementado localmente em 03/12/2026.** Este documento não
autoriza uma implantação, um corte de histórico ou envios reais. O motor atual e
os dados da HML permanecem preservados. A V2 deve ser construída separadamente;
compatibilidade com o código ou o esquema atual não é requisito do novo núcleo.

### Etapa local de 03/12/2026

Implementados em `services/alertad_v2` captura em lotes, checkpoint atômico,
plano durável de vias recente/histórica, lacunas de retenção, processamento
incremental exato, estado de bloqueio, exceção de falhas de acesso, quarentena
e outbox interna em banco de efeitos separado. Os 117 testes locais passaram,
incluindo interrupções reais antes/depois do commit de captura, replay entre
efeito e confirmação de consumo, referência exata de contagens e alertas
recentes antes de drenar 20 mil eventos antigos.

Esta etapa usa SQLite local DELETE/FULL como backend de bancada. O adaptador
Windows local e seu isolamento em subprocesso foram implementados e testados
com API falsa. Em 03/12/2026 o usuário confirmou leitura real no Rigel, com
31 eventos históricos e conclusão em 1,125 segundo, sem banco ou worker.
Implementada orquestração finita de HML, lock de instância, heartbeat sanitizado,
retentativa de contenção e pressão de fila/disco. Sua execução nativa com bancos
próprios foi confirmada pelo usuário: 1.131 entradas capturadas e consumidas,
fila zerada, zero retentativas SQLite e zero envios externos em 290 rodadas.
O procedimento e os limites estão em `ALERTAD-V2-HML-LIMITADA.md`; a recuperação histórica
fica pausada por padrão enquanto o worker manual da V1 continua executando.
Implementadas separadamente as políticas de validade, agenda de reconciliação,
pedidos manuais idempotentes e intenções de aviso, com 21 testes simulados e
adaptador PowerShell de leitura com timeout. O usuário confirmou uma leitura
real de uma conta em 2,594 segundos, com validade, última troca e bloqueio válidos,
sem banco, worker ou mensagens. O piloto integrado opcional usa executor AD,
conexão, lock e heartbeat próprios; testes provaram captura e detecção enquanto
a consulta AD simulada aguardava. O usuário confirmou o piloto integrado nativo:
751 entradas capturadas e consumidas, uma consulta AD, fila zerada e nenhuma
falha de consulta, contenção SQLite ou envio externo. O teste nativo de recuperação
capturou e consumiu 23.784 entradas, mantendo fila zerada e sem envios, mas restaram
duas faixas e duas lacunas; não há aceite de recuperação completa. Corrigida em
teste local uma possível falsa lacuna por serialização equivalente de bookmark;
os registros reais serão conferidos por resumo somente leitura. O procedimento
está em `ALERTAD-V2-HML-LIMITADA.md`. A expansão à operação, transporte
externo, projeções web, supervisão operacional e paridade completa com a V1 ainda
não estão concluídos. Não há serviço implantável. As metas de segurança e
latência abaixo continuam sendo critérios a validar; o contexto dos alertas
permanece marcado como incompleto. Detalhes e comandos estão no README do módulo.

## 1. Problema que precisamos resolver

O monitor precisa acompanhar atividade recente mesmo durante a recuperação de
uma interrupção. Um processo ativo, com contadores crescendo, não significa que
ele esteja oferecendo visibilidade atual. A interface deve distinguir atraso,
ausência de eventos, falha de coleta e ausência de achados de segurança.

Evidências desta investigação:

- Foi observado atraso superior a 24 horas entre ocorrências e a posição dos
  dados armazenados. A ocorrência máxima é apenas uma referência: eventos
  encaminhados podem chegar fora de ordem.
- Um commit com `sqlite3.OperationalError: database is locked` encerrou uma
  execução. O processamento contínuo não tratava essa contenção.
- A instrumentação capturou `EvtNext/1734` e recuperação de bookmarks com
  `EvtSeek/1168`. A chamada responsável pelo 1734 foi identificada; sua causa
  completa não foi comprovada.
- O perfil mostrou execução SQL de aproximadamente 38–42 segundos em janelas de
  60 segundos, commits de aproximadamente 10–12 segundos e leitura de páginas
  Windows abaixo de um segundo. Os tempos têm sobreposição e não devem ser
  somados como componentes independentes.
- O processamento confirma eventos individualmente e recalcula consultas de
  janela a cada inserção. A ingestão drena o backlog antes de retornar; métricas
  finais de ciclo podem ficar horas sem publicação.

Essas evidências justificam separar captura durável, detecção e apresentação.
Não demonstram que trocar apenas o banco, aumentar o batch ou adicionar threads
resolveria o problema.

## 2. Critério de reaproveitamento

Reaproveitar somente comportamento necessário, contratos úteis e componentes
que passem nos testes da V2. Não copiar o pacote v1 inteiro para outro diretório.

| Item atual | Tratamento proposto |
| --- | --- |
| Regras de acesso, bloqueio, desbloqueio e validade | Especificações e testes de aceitação; nova execução desacoplada da coleta |
| Identidade dos eventos e testes de deduplicação | Preservar invariantes comprovadas; adaptar implementação se necessário |
| Parser e normalização de eventos | Candidatos a reaproveitamento após revisão e testes de carga |
| Consultas AD e clientes Graph | Candidatos a adaptadores isolados, com timeout e testes simulados |
| Interface aprovada do Sentinel | Reutilizar apresentação e contrato útil; acrescentar saúde e frescor dos dados |
| Banco atual | Preservar como histórico; conversão explícita, sem impor esquema 7 à V2 |
| Loop atual de ingestão, transação por evento e consultas repetidas | Substituir pelo novo motor |
| Scripts de investigação e instrumentação | Ferramentas auxiliares; não tornam parte obrigatória da operação |
| Correlação experimental entre protocolos | Permanece experimental; não promover a contagem de logins únicos por inferência |

Regras já solicitadas continuam requisitos, incluindo: exceção da conta Fortinet
somente para avisos de falhas de acesso; preservação de registros e contagens;
bloqueios e validade monitorados; consulta diária de validade; consulta manual
extra sem disparar mensagens repetidas; prazos de 14, 7, 3, 2 e 1 dia; política
de Teams diário e e-mail na expiração e consolidação de sexta; verificação de
bloqueio após 65 minutos e até duas consultas adicionais a cada cinco minutos.
Uma mudança de regra exige decisão própria, não pode vir disfarçada de otimização.

## 3. Arquitetura proposta

```mermaid
flowchart LR
    W[ForwardedEvents local] --> R[Leitura recente]
    W --> H[Recuperação histórica limitada]
    R --> Q[Fila local durável em lotes]
    H --> Q
    Q --> P[Processamento com prioridade ao recente]
    P --> S[Estado e resumos incrementais]
    P --> O[Fila de notificações]
    S --> U[Sentinel: detalhes e saúde]
    O --> D[Entregas independentes]
    A[Rotinas AD e comandos manuais] --> P
```

As caixas são responsabilidades; não significam criar um servidor ou serviço
corporativo para cada uma. A implantação inicial pode continuar local no Windows,
com um supervisor e componentes isolados. Não há necessidade demonstrada de Kafka,
Redis ou uma infraestrutura distribuída para começar.

### Captura durável

- Ler, validar o envelope mínimo, normalizar identidade e persistir em lotes.
- Não consultar AD, recalcular regras, enviar mensagens ou construir resumos web
  no caminho crítico da captura.
- Separar o tamanho de cada chamada nativa do tamanho de um commit. Várias páginas
  nativas podem compor um lote durável.
- Limitar lotes por quantidade, bytes e tempo de formação. Referência inicial de
  bancada: até 500 eventos ou 250 ms, ajustável após medição; não é limite validado
  no Rigel.
- Confirmar eventos e checkpoint da captura na mesma transação. Só então considerar
  a posição avançada. Um lote não confirmado é relido e deduplicado.
- Validar completamente cada lote antes da escrita; evento inválido recebe registro
  de quarentena com evidência restrita, sem travar indefinidamente os posteriores.
- Manter conexões de escrita sob responsabilidade explícita e reutilizá-las;
  não abrir e confirmar uma conexão nova para cada evento.

### Processamento e projeções

- Consumir a fila em lotes curtos, com limite de tempo por rodada.
- Aplicar contagens incrementais por conta e protocolo, expirando contribuições
  fora da janela. Não repetir uma varredura completa da hora para cada evento.
- Preservar a janela exata e o tratamento de eventos atrasados. Agregações por
  minuto sem correção nas bordas não são equivalentes aos limiares atuais.
- Confirmar estado, alertas, cursor de processamento e registros de entrega em
  uma única transação do armazenamento de aplicação.
- Garantir idempotência por evento e por alerta lógico. Um replay não pode duplicar
  o efeito das regras ou gerar uma tempestade de notificações.
- Manter resumos prontos para leitura: o dashboard não deve disparar varreduras
  extensas sobre os eventos brutos.
- Rotinas de validade, reconciliação AD e pedidos manuais têm agenda própria e
  orçamento de execução; um backlog de autenticação não pode adiá-las indefinidamente.

### Entregas

- Canal e destinatário têm estado próprio, timeout, retentativas limitadas e prazo
  de retomada. Indisponibilidade do Graph não bloqueia captura ou detecção.
- O aviso lógico e sua solicitação de entrega são duráveis antes do envio externo.
- Não prometer entrega exatamente uma vez: se o provedor aceitar e o processo
  cair antes da confirmação local, o resultado pode ficar incerto. Registrar e
  tratar essa condição explicitamente.
- Testes locais usam notificadores falsos; envios reais continuam exclusivos do
  responsável autorizado.

## 4. Recuperação sem deixar o presente atrás do passado

Dois cursores de origem, recent e recovery, têm finalidades diferentes. Não são
dois workers da V1 escrevendo livremente no mesmo banco.

Na retomada com backlog:

1. Estabelecer e persistir um marco da posição atual da fonte.
2. Iniciar captura dos registros posteriores a esse marco pela via recente.
3. Recuperar o trecho anterior pelo cursor histórico, limitado pelo marco.
4. Dar prioridade à persistência e detecção recentes. A recuperação antiga usa
   capacidade restante e tem limites por rodada, sem monopolizar escrita ou CPU.
5. Deduplicar as sobreposições e registrar a cobertura efetivamente recuperada.

O marco usa identidade e bookmark do canal, não subtração de EventRecordID nem
somente horário de ocorrência. Um evento antigo pode chegar ao canal agora e
precisa ser preservado como chegada tardia.

O novo desenho precisa explicitar o contexto incompleto de uma janela de uma
hora. Ao retomar, priorizar a reconstrução desse contexto recente; não mostrar
contagens ou estado como completos enquanto isso não estiver comprovado. Um
bloqueio diretamente evidenciado e achados novos não esperam toda a recuperação
histórica. Eventos tardios da janela corrente reavaliam o estado com idempotência;
histórico profundo não substitui o estado atual por um estado antigo.

Replay histórico não dispara Graph em massa por padrão. Política de geração e
apresentação de alertas históricos é separada da política de aviso operacional
atual, preservando data da ocorrência e data do processamento.

Se a fonte já sobrescreveu registros, registrar lacuna de cobertura. Não há como
garantir recuperação de dados que não existem mais no Event Log nem em uma cópia
durável. Nunca saltar silenciosamente para o fim e informar que a recuperação
foi completa.

## 5. Armazenamento e limites reais

Proposta inicial a provar em bancada: fila de captura e armazenamento de aplicação
separados, cada um com transações curtas e dono das escritas. A detecção não deve
reter o recurso de escrita da captura enquanto executa suas consultas.

SQLite continua candidato, não obrigação. Avaliar WAL em disco local com
durabilidade FULL e runtime corrigido. WAL reduz a disputa entre leitores e
escritores, mas continua permitindo apenas um escritor por banco e exige gestão
de checkpoints, leitores longos e crescimento dos arquivos auxiliares. A mesma
unidade física continua sendo um recurso compartilhado; separar arquivos não
elimina gargalos do disco.

Antes de adotar WAL, registrar a versão real de SQLite usada pelo Python. A
documentação oficial registra correção do WAL-reset em 3.51.3 e posteriores e
backports 3.44.6/3.50.7; selecionar runtime suportado e corrigido, não simplesmente
ativar WAL no banco existente com o Python instalado atualmente.

Os dois bancos não compartilham uma transação atômica. Portanto: primeiro
confirmar o efeito no armazenamento de aplicação; depois confirmar o consumo
da fila. Se houver queda entre essas etapas, reler a entrada e reconhecer o
efeito já aplicado pela chave idempotente. Nunca apagar ou liberar a entrada
durável antes da confirmação do efeito.

A interface não escreve diretamente nas tabelas centrais de eventos e estado.
Comandos manuais usam uma porta própria, com validação de identidade, pedido
idempotente e confirmação durável. O transporte local será escolhido e validado
no protótipo de integração; não há endpoint novo exposto nesta proposta.

Se a solução local não sustentar a carga de aceitação com margem, reavaliar
armazenamento, incluindo PostgreSQL. Essa troca depende de capacidade medida e
da infraestrutura disponível, não de preferência por tecnologia.

## 6. Recuperação de falhas e supervisão

| Situação | Comportamento exigido |
| --- | --- |
| Queda antes do commit de captura | Reverter lote; reler do checkpoint durável |
| Queda depois da captura e antes da detecção | Reprocessar a fila persistida |
| Queda depois de confirmar regra e antes de confirmar consumo | Replay idempotente, sem repetir efeito |
| SQLite ocupado | Espera limitada, nova tentativa, telemetria; preservar progresso confirmado |
| Falha de permissão, corrupção ou disco indisponível | Saúde crítica e diagnóstico explícito; não mascarar como contenção transitória |
| Erro nativo repetido ou chamada travada | Timeout/supervisão do leitor, recriação controlada e retomada a partir de posição durável |
| Bookmark indisponível | Reconciliação de cobertura e recuperação limitada; não resetar silenciosamente todo o motor |
| Falha do Graph | Fila de entrega pendente, sem interromper ingestão |
| Evento inválido | Quarentena restrita e continuidade dos demais |
| Fila crescendo ou disco próximo do limite | Pressão explícita, reserva para captura recente, alerta de saúde e ausência de ACK de dados não duráveis |

Um componente de supervisão deve observar coleta, processamento e entrega
separadamente. Reinício automático usa limite e backoff para evitar ciclos de
falha silenciosos. A última exceção fatal precisa aparecer no diagnóstico
estruturado, não somente em um stderr que o Agendador descarta.

Saúde não pode depender exclusivamente do processo que pode parar. O Sentinel
deve detectar heartbeat vencido por outro caminho. Indisponibilidade do host
inteiro exige monitoramento externo ao host; o mesmo processo ou servidor parado
não consegue garantir seu próprio aviso.

## 7. Observabilidade útil ao operador

Exibir e registrar, com periodicidade independente do fim de uma recuperação:

- vida e progresso da captura recente, recuperação histórica, detecção e entrega;
- eventos capturados, aplicados, repetidos e em quarentena;
- fila recente e histórica, idade da entrada pendente mais antiga e taxas de
  entrada/saída em intervalos definidos;
- latência captura → processamento → criação de alerta → entrega;
- datas de ocorrência e captura separadas, sem confundir chegada tardia do WEF
  com lentidão interna;
- última leitura bem-sucedida, posição recente observada e cobertura/lacunas;
- utilização de memória, espaço livre, tamanho da fila e tempo das transações;
- estado da janela de contexto: completa, reconstruindo ou indisponível.

Na tela, ausência de coleta ou dados atrasados não pode parecer conta OK.
O monitoramento em tempo recente e a recuperação histórica devem ter indicadores
separados. A comunicação deve mostrar a limitação e a última evidência válida.

## 8. Critérios propostos de aceitação

São objetivos a validar, não desempenho já alcançado:

- Em carga sustentada de três vezes o pico real medido, fila recente estável e
  percentil 95 de captura durável → alerta interno em até 30 segundos.
- Após reinício de componente recuperável, via recente operacional em até 60
  segundos; reconstrução histórica permanece separada e visível.
- Com backlog sintético equivalente a 24 horas, injetar ocorrências recentes de
  teste e demonstrar que são detectadas dentro do objetivo, sem esperar drenar
  o passado.
- Nenhum evento confirmado na fila durável é perdido em interrupções simuladas;
  antes do commit, a recuperação depende de a origem ainda reter o evento.
- Nenhum alerta lógico duplicado nos testes de replay, cruzamento das duas vias,
  eventos fora de ordem e queda em cada fronteira de commit.
- Memória, tamanho de lote e concorrência têm limites; não carregar todo o
  histórico em RAM nem abrir concorrência ilimitada.
- Leituras da interface e consultas administrativas não provocam encerramento
  silencioso ou fome da captura recente.
- Erros de AD, Graph, permissões, disco, retenção e entrada inválida têm testes
  próprios e estado operacional observável.

O pico real e os recursos disponíveis ainda não foram caracterizados. As taxas
curtas da V1 não definem a capacidade exigida. Na bancada, variar entradas de 10,
50, 100, 500 e 1.000 eventos/s, com diferentes concentrações por conta, e medir
o ponto de saturação. A homologação no hardware alvo deve validar os objetivos;
não publicar capacidade ou prazo de recuperação com base apenas no notebook.

O tempo de encaminhamento dos DCs até o canal local também precisa ser medido.
Uma V2 rápida não elimina atraso que já ocorreu antes de o evento ficar
disponível para ela.

## 9. Sequência de desenvolvimento e transição

1. Criar núcleo isolado da V2 com contratos pequenos e regras de aceitação. Não
   modificar o loop antigo para fingir que ele já é o novo motor.
2. Provar captura em lotes e checkpoint atômico, com fonte simulada e crashes
   em cada fronteira. Medir vazão e durabilidade antes de adicionar regras.
3. Implementar via recente e recuperação limitada; provar que backlog de 24 horas
   não atrasa achados recentes e que lacunas são visíveis.
4. Implementar contadores incrementais e comparar com uma referência exata das
   regras, incluindo a borda temporal e todas as ordens relevantes de chegada.
5. Integrar estado, rotinas AD, pedidos manuais, projeções Sentinel e outbox,
   usando clientes falsos. Preservar o front útil sem acoplar ao banco legado.
6. Validar falhas, pressão de disco, consultas concorrentes e carga prolongada;
   revisar backup/restauração e retenção.
7. Homologar com banco próprio da V2, sem mensagens reais. Não executar dois
   motores concorrendo pelo mesmo banco atual.
8. Submeter alterações e documentação por PR. Envios e implantação produtiva
   continuam com os responsáveis autorizados. Rollback preserva o histórico e
   distingue eventos capturados dos já processados.

O código V1 com correções, seus bancos e ferramentas não serão apagados durante
esse trabalho. O legado não impõe compatibilidade interna, mas serve como
histórico e como referência de comportamento onde estiver comprovadamente correto.

## 10. Referências primárias consultadas

- [SQLite: transações e concorrência](https://www.sqlite.org/lang_transaction.html).
- [SQLite: WAL, restrições e versões corrigidas](https://www.sqlite.org/wal.html).
- [Microsoft: bookmarks do Windows Event Log](https://learn.microsoft.com/en-us/windows/win32/wes/bookmarking-events).

As fontes sustentam propriedades das tecnologias. A arquitetura, os objetivos de
latência e as escolhas de componentes acima são propostas para o AlertAD e ainda
precisam ser demonstrados pelos testes definidos neste documento.
