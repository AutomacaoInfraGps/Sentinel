# AlertAD V2 — retenção

## Política

| Dados | Retenção |
|---|---|
| Conteúdo bruto de eventos já processados | 48 horas pela data de ocorrência. |
| Detalhes de autenticação por conta | Sete dias pela data de ocorrência. |
| Eventos pendentes de processamento | Preservados integralmente até o processamento. |
| Checkpoints, identidades e assinaturas dos eventos | Preservados para retomada e deduplicação. |
| Bloqueios, alertas, avisos de senha, totais diários e estado das contas | Preservados. |

A limpeza não altera dados V1, logs, backups ou arquivos de escopo. Os gráficos
e o ranking continuam usando alertas e resumos persistidos. A lista de
autenticações de uma conta deixa de mostrar detalhes com mais de sete dias.

Eventos exatamente no limite ainda são preservados; somente os anteriores ao
corte são elegíveis. Conteúdo bruto removido recebe um marcador explícito de
retenção. O identificador, digest, posição e vínculo com a fila permanecem,
permitindo reconhecer releituras, confirmar novamente um lote e detectar
conflitos sem recuperar o conteúdo eliminado.

As identidades e os resumos continuam crescendo. Esta política reduz os dados
volumosos e não define prazo de exclusão de todo o histórico do projeto.

## Limpeza automática

O worker executa a retenção após o processamento, na mesma thread proprietária
dos bancos. Cada passo examina até 250 registros por banco e usa transações
curtas. A varredura tem um limite superior fixado no início; novos eventos
ficam para a próxima. Depois de completar, outra varredura começa em uma hora.

Contenção não encerra a coleta: a manutenção tenta novamente. Um prazo de
execução SQL interrompe operações demoradas e reduz o lote da próxima tentativa.
Não é criado um índice grande na primeira execução, nem realizada migração de
esquema. Depois de reiniciar, a varredura começa novamente; repetir a limpeza
não duplica nem remove efeitos já preservados.

O heartbeat contém `retention`, com política, estado, contadores de conteúdo
removido, detalhes excluídos, tamanho do lote e retentativas SQLite. Esses
contadores se referem à execução atual. A manutenção exige reserva mínima de
128 MiB; isso não substitui a reserva e o controle de disco da captura.

## Inspeção sem alterações

Depois de receber o código atualizado pelo Git, executar no servidor:

```powershell
& 'C:\AlertAD-Test\app\.venv\Scripts\python.exe' -B `
    'C:\Automacao\services\alertad_v2\scripts\maintain_retention.py' `
    --state-dir 'C:\AlertAD-Test\v2-integrated'
```

O padrão é somente leitura. Informa tamanho dos bancos e páginas livres para
reutilização interna. Não inicia worker, consultas AD ou envio de mensagens.

## Aplicação offline na base existente

Manter a tarefa V2 parada e um backup já conferido. O comando abaixo executa
uma varredura com limite de 30 minutos e progresso periódico. Confere as
identidades dos bancos e obtém os locks do worker, executor AD e publicação
antes de permitir gravação. Não exige editar o heartbeat após uma parada
forçada pelo Agendador.

```powershell
& 'C:\AlertAD-Test\app\.venv\Scripts\python.exe' -B `
    'C:\Automacao\services\alertad_v2\scripts\maintain_retention.py' `
    --state-dir 'C:\AlertAD-Test\v2-integrated' --apply --duration 1800
```

`status=OK` com `retention.status=sweep_complete` confirma o término da
varredura. `INCOMPLETE` indica término do prazo, contenção ou reserva insuficiente;
os lotes já confirmados permanecem aplicados. Reexecutar é idempotente. Banco
com esquema ou identidade incompatível é recusado, sem inicialização automática.

## Tamanho físico e espaço no servidor

A retenção libera páginas para o SQLite reutilizar. Ela não devolve esse espaço
ao sistema operacional imediatamente. O relatório compara `file_bytes` e
`reusable_page_bytes` antes/depois; aumento das páginas reutilizáveis já permite
absorver gravações sem o mesmo crescimento físico anterior.

O comando não executa `VACUUM`, não cria outra cópia integral e não apaga backups.
Compactar fisicamente é uma manutenção separada, que exige avaliar espaço
temporário e backup. Com apenas 3,87 GB livres no disco, não executar compactação
sem essa avaliação. Não é possível prometer crescimento zero: identidades,
alertas, resumos e conteúdo ainda dentro do prazo continuam sendo armazenados.
