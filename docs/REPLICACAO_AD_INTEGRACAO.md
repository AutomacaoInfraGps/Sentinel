# Integração da Replicação AD ao Sentinel

## Fluxo implementado

O serviço web inicia o gerenciador existente. Sua tarefa de replicação chama
`services.replication_runtime.run_cycle`, que executa inventário, sondagens,
consultas de infraestrutura e compartilhamentos, falhas/fila, DCDiag, horário
e resumo do repadmin. O relatório completo é publicado atomicamente em
`instance/replication-ad/report.json`.

Foi mantida a espera atual de **300 segundos após cada execução**. Uma coleta
de aproximadamente dez minutos implica cerca de quinze minutos entre inícios.
A primeira execução ocorre quando o gerenciador inicia. Os demais componentes
continuam em suas tarefas independentes. O fluxo exige Windows, host Rigel e
modo de produção, usando a identidade Windows do processo do Sentinel.

O repadmin usa `/replsummary nc:DC=galaxia,DC=local /bysrc /bydest`, com o PDC
identificado como homeserver. Seu processo tem limite de 120 segundos, sujeito
ao limite global de trinta minutos. Não há inventário de floresta. Os contadores
de falhas são lidos da fração falhas/total; percentual não é tratado como
quantidade de falhas. Uma coleta parcial continua sendo publicada com motivos.

A sintaxe das duas seções é documentada pela
[Microsoft](https://learn.microsoft.com/en-us/previous-versions/windows/it-pro/windows-server-2012-r2-and-2012/cc835092(v=ws.11)).
O seletor `nc:` e homeserver foram conferidos também em `repadmin /listhelp`.

## Tela e compatibilidade

O resumo e os detalhes vêm do mesmo ciclo. A associação entre nome curto e
nome completo usa apenas correspondência única no inventário, sem juntar
nomes ambíguos. Uma falha confirmada no resumo ou nas consultas de falhas/fila
prevalece no indicador; dados insuficientes permanecem inconclusivos.

Se o resumo do ciclo falhar, a tela mostra essa condição e deixa suas métricas
indisponíveis. Não injeta um resumo antigo nos detalhes novos. Relatórios
anteriores sem resumo unificado preservam o caminho de leitura legado.

Para consumidores existentes, a rotina usa a fronteira de persistência já
presente na main. A revisão é capturada antes da coleta. Quando PostgreSQL é
a autoridade, as fontes local e pública são publicadas na mesma transação,
com revisão esperada, sem recriar JSON ou HTML legado. Autoridade indisponível,
flags inválidas, conflito de revisão ou falha de commit não iniciam fallback
em arquivos. Os detalhes privados só aparecem junto ao resumo SQL quando os
conteúdos do mesmo ciclo correspondem; divergência é sinalizada na tela.

No modo legado, a fronteira publica `data/replicacao.json` e o JSON público;
depois são atualizados os dois artefatos HTML. Os JSONs mantêm o formato legado
e horários de Brasília. Nenhuma tabela SQL, flag de backend ou credencial é
alterada por esta entrega. A migração SQL existente conserva sua ativação própria.

O dashboard reutiliza esses artefatos em vez de executar outro repadmin. O
botão **Atualizar coleta** solicita a mesma rotina em segundo plano. A página
acompanha o estado por uma rota autenticada e recarrega o resultado ao terminar.
O endpoint legado de execução também encaminha ao mesmo ciclo e responde
202 quando a solicitação é aceita ou já existe coleta ativa. A API pública
prefere o JSON configurado e mantém o caminho antigo como fallback.
Travas de ciclo e coletor impedem execuções simultâneas, inclusive entre pedido
manual e tarefa automática. A atualização manual também usa a conta do serviço.

## Aplicação no Rigel

A implantação ocorre exclusivamente pelo fluxo Git. Os pacotes de validação
servem para testes isolados e não substituem os arquivos da aplicação instalada.

1. Abra o PR da branch de trabalho para a `main`, revise as alterações e faça
   o merge pelo processo do projeto.
2. No Rigel, atualize o checkout da `main` pelo procedimento Git existente,
   sem trabalhos ativos, e reinicie o serviço pelo procedimento existente.
   Preserve a conta configurada no serviço e confira que é a conta validada.
3. A coleta começará no gerenciador. Acompanhe sua conclusão na tela de
   Replicação AD e confirme também a atualização do dashboard e do JSON legado.

O projeto instalado deve manter suas dependências existentes, incluindo
Flask, ActiveDirectory/RSAT, utilitários do AD e tzdata no Python. Os módulos
compartilhados `core.secret_store` e `services.access_review_v1.process_guard`
continuam sendo usados. Não é necessário criar uma tarefa agendada adicional
nem executar o Python com outra identidade.

Para voltar à versão anterior, reverta a alteração pelo fluxo Git do projeto,
atualize o checkout no Rigel e reinicie o serviço pelo procedimento existente.
Preserve os arquivos de dados e a configuração do serviço. O relatório completo
e os logs da validação servem como evidência da execução.

A integração foi implementada e testada localmente. A execução automática
dentro do serviço instalado ainda precisa ser conferida no Rigel após aplicar
os arquivos.

## Verificações locais em 15/12/2026

Passaram 117 testes cobrindo coleta, falhas de etapas, publicação de caches,
rotas, intervalo do gerenciador, contratos do catálogo e leitor SQL, preservação
de snapshots e compatibilidade da API pública. A bateria portátil passou em
36 testes e 64 cenários, sem testes ignorados, a partir da pasta distribuída.

O navegador foi conferido com inventário exportado e resumo simulado: 35 DCs
sem duplicação, três origens, alerta do resumo preservado quando detalhes estão
sem falhas, horários de Brasília mesmo em navegador com outro fuso, filtros,
quatro cards, disposição móvel e atualização após conclusão assíncrona.

## Preparação do PR em 16/12/2026

Mantida a espera de 300 segundos após cada execução conforme decisão do dono
do projeto. Incorporada a main atual, incluindo a autoridade SQL da replicação,
com revisão antes da coleta, CAS na publicação, bloqueio de fallback e associação
dos detalhes apenas à revisão SQL correspondente. Os pacotes ficam restritos
a testes isolados; a implantação segue PR, merge na main, pull e reinício no Rigel.
Após a conciliação com a main, passaram 247 testes da suíte de replicação,
incluindo publicação, revisão concorrente, ativação, leitores e persistência SQL.
