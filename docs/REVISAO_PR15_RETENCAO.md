# Revisão do PR 15 — retenção AlertAD V2

Head revisado: `5a79f325908708419da78540d9e0fee02ff35103`.
Main integrada para teste: `4fb456db1786ad670ef6ed38528e52025ca4400c`.

Integração sem conflitos. A retenção atua somente no conteúdo bruto processado com mais de 48 horas e nos detalhes de autenticação com mais de sete dias. Fila pendente, identidades, checkpoints, agregados, alertas e bloqueios permanecem preservados. Não foi necessário alterar a implementação da retenção nesta revisão.

Em 21/12/2026 passou o comando `python -B services/alertad_v2/scripts/validate_release.py`: núcleo V2 e recuperação, regressão V1, contratos e permissões do Sentinel, frontend e Fortinet, cenário integrado de 50 mil eventos sintéticos e conferência de whitespace. A bateria usa bancos temporários e fontes simuladas, sem consultas corporativas ou mensagens externas. Não comprova carga nativa em produção.

Este PR mantém os bancos SQLite existentes do AlertAD; não é uma migração deles para PostgreSQL. A retenção automática depende da atualização e do reinício do worker V2 que efetivamente executa essa instalação. Reiniciar apenas o serviço web do Sentinel não comprova reinício de um worker independente. A limpeza offline com `--apply` não foi executada e continua sendo uma operação explícita separada. Não há compactação física automática nem remoção de backups.
