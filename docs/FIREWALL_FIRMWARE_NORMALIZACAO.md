# Correção de firmware — 22/12/2026

## Fluxo e causa

O inventário do FortiManager alimenta `_formatar_firmware_firewall` nos fluxos
de diagnóstico, coleta regional, coleta completa e sincronização do inventário.
O resultado segue para `assess`, apresentação e persistência. A rotina anterior
concatenava a base `7.0` com `mr=4` e `patch=13`, produzindo `7.0.4.13`.
Também eliminava números repetidos e descartava zeros pelo uso de `or`.

## Correção adotada

Uma versão explícita completa nos campos firmware, firmware_version, os_version,
os_ver ou version prevalece sobre componentes redundantes, nessa ordem. Campos
ausentes e marcadores N/A, none e unknown são ignorados. Uma fonte prioritária
malformada não é substituída silenciosamente por outra: retorna vazio.

Sem versão completa, a base vem de os_ver, os_version ou major; seu primeiro
componente é o major. mr prevalece sobre minor; na ausência deles, usa-se o
segundo componente da base. patch prevalece sobre patch_level. Todos os três
componentes são obrigatórios e numéricos. version=700 isolado não é uma versão.
Zeros e repetições são preservados. Build e maturidade existentes não são
duplicados. Versões explícitas completas conflitantes com componentes avulsos
prevalecem por serem a representação completa fornecida pelo inventário.

O parser de releases recusa correspondências parciais de quatro componentes.
Por solicitação do usuário, a apresentação na página oculta `build2933` ou
`Build 2933`, preservando versão e maturidade. O inventário mantém o build coletado.
Prefixo v, build e maturidade permanecem aceitos. A regra de família major.minor,
GA e compatibilidade por modelo não foi alterada.

| Entrada | Antes | Depois |
|---|---|---|
| os_ver=7.0, mr=4, patch=13, build=2933 | 7.0.4.13 | 7.4.13, build2933 |
| os_ver=7.0, mr=4, patch=4 | repetição eliminada | 7.4.4 |
| os_ver=7.0, mr=0, patch=0 | componentes descartados | 7.0.0 |
| parser recebe 7.0.4.13 | interpreta (7,0,4) | unknown |

## Verificação e persistência

Após incorporar origin/main 943ab72 sem commit, passaram 212 testes de firewall:
normalização real, releases, fallback, cards e consumidores de observações.
A nova regressão executa a coleta com normalizador e avaliação reais, validando
publicação SQL simulada e JSON temporário. A extração AST executa a função real
sem inicializar o aplicativo nos testes isolados. A suíte completa não foi
executada. Os testes que importam o aplicativo acionam consultas de leitura ao
Zabbix na inicialização; nenhuma alteração de equipamento foi executada.

O cache local consultado não contém firmware com quatro componentes; o snapshot
operacional local não contém firewalls. Isso não comprova o estado do servidor.
Não foi aberta conexão ao banco produtivo. A main agora contém o repositório
de observações: ele preserva o firmware e a avaliação no documento primário e
projeta inventário e licenças normalizados na mesma transação. Leitores não
recalculam automaticamente a versão histórica.

## Atualização dos registros

Após publicação autorizada do código, use Atualizar na página Firewalls, que
força uma coleta e publicação no backend selecionado. Confira firmware, família,
indicador e horário/revisão da nova coleta. Use o diagnóstico autenticado existente
para conferir os componentes do inventário quando necessário, sem compartilhar
payload bruto. A sincronização normal do inventário atualiza seus consumidores.
Uma falha preserva o snapshot anterior; não confirma sua correção. Não apagar
cache, carregar novamente o banco, executar UPDATE direto ou reescrever histórico.
Projeções derivadas serão renovadas pelos fluxos oficiais existentes.

## Revisão e rollback

Mudanças próprias: web_config.py (normalização), services/firewall_releases.py
(limites do parser), nova suíte de normalização e uma regressão nos consumidores
de observações, README e este documento. As demais mudanças staged pertencem
à integração da main. Não houve commit, push, implantação ou reinício de serviço.
O merge permanece aberto por solicitação de não criar commits automaticamente.

Para revisar a correção separadamente do merge: `git diff origin/main -- web_config.py
services/firewall_releases.py tests/unit/firewall_observation_consumers_test.py`.
Inclua também o novo teste ainda não rastreado ao revisar.

Rollback após um futuro commit: reverter somente o commit da correção pelo fluxo
normal de revisão, mantendo a main incorporada. Reiniciar serviços exige autorização
operacional. Não restaurar dump nem apagar observações para reverter código.
O código antigo reintroduz o defeito; novas coletas devem ficar sob revisão até
uma correção substituta. Não migrar dados históricos durante esse rollback.
