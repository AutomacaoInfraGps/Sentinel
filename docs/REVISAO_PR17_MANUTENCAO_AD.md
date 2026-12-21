# Revisão do PR 17 — backend de manutenção AD

Head revisado: `15f8817bbedcc52126dd08b03c06b944bc86fec9`.
Main integrada para teste: `4fb456db1786ad670ef6ed38528e52025ca4400c`.

Integração sem conflitos de arquivos. O módulo é independente do serviço web. Copiar o código ou reiniciar o Sentinel não registra tarefas, altera o AD ou envia notificações Graph.

## Correção

A proteção de controladores verificava somente `SERVER_TRUST_ACCOUNT` (`0x2000`). RODCs usam a marca `PARTIAL_SECRETS_ACCOUNT` (`0x04000000`) com `WORKSTATION_TRUST_ACCOUNT`. A marca dos RODCs também bloqueia agora as exclusões, tanto na seleção inicial quanto na releitura anterior à alteração. Referência: [Microsoft, objeto de controlador somente leitura](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-adts/73d11ea7-e634-453e-944d-559654cc91c5).

O teste novo falhou antes da correção e passou depois. Cobre um RODC antigo sem `adminCount` ou proteção de exclusão e uma alteração para RODC detectada apenas na releitura, nas duas rotinas de exclusão.

## Verificações em 21/12/2026

- 148 verificações PowerShell aprovadas com módulo ActiveDirectory sintético, incluindo `-WhatIf`, limites de lote, releitura, objetos protegidos e diário de resultado incerto.
- 19 testes Python aprovados com Graph simulado, cobrindo destinatários Infra, retenção de pendências, concorrência, histórico e ausência de envio em simulação.
- `git diff --check` aprovado.

Não foram executadas consultas AD reais, alterações no domínio, envios Graph ou instalação de tarefas. A V2 de baseline regional não é carregada pela V1 operacional.

## Implantação e ativação

O merge entrega somente o código. Ativação operacional exige configuração local, estado privado, conta gMSA e direitos delegados, revisão das exclusões e limites e simulação aprovada. Sem `-Apply`, o executor simula; `-Apply -WhatIf` também não realiza alterações. O envio Graph requer o comando explícito de envio ou tarefa instalada com `-Apply`.

O novo módulo usa diário JSONL e fila de entregas SQLite privados. Não migra esse novo estado para PostgreSQL e não altera os seletores SQL dos outros módulos. A implantação não deve ser descrita como conclusão da migração integral de persistência do Sentinel. Não execute os scripts de registro ou de aplicação apenas para atualizar o código.
