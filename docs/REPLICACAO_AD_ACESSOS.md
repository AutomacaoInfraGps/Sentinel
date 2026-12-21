# Consultas restritas da Replicação AD

Inventário preservado em 15/12/2026 a partir das recusas observadas no Rigel.
Estas consultas foram retiradas da coleta padrão e da apresentação dos
relatórios anteriores. A retomada depende de delegação validada para a conta
que executa a automação.

| Consulta | Informação consultada | Recusa observada |
| --- | --- | --- |
| DCDiag Services | Gerenciador de serviços e serviços do AD | Acesso negado ao Service Control Manager |
| DCDiag SysVolCheck | Chave remota SysVolReady | Leitura do registro negada |
| DCDiag Replications | Diagnóstico DsReplicaGetInfo | Replication access was denied |
| DCDiag NetLogons | Privilégios de logon pela rede | Conta sem permissão para concluir a verificação |
| w32tm /query /computer:ALVO /status | Estado administrativo do Windows Time | Código 0x80070005 |

A coleta padrão mantém Connectivity, Advertising, KnowsOfRoleHolders e
RidManager no responsável pelo RID. A medição NTP com stripchart permanece
disponível. Registros já exportados são preservados em seus arquivos originais.
