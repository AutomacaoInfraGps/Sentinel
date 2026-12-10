# Auditoria consolidada dos leitores

O comando `scripts/database/audit_readers.py` verifica as configuracoes e os
arquivos de telemetria dos 16 leitores opcionais preparados ate dezembro de 2026.
Executar no Rigel, no perfil de producao, com o Python do Sentinel:

```powershell
& 'C:\Automacao\.venv31410\Scripts\python.exe' -B -X utf8 `
    'C:\Automacao\scripts\database\audit_readers.py'
```

Nao consulta PostgreSQL, HTTP, equipamentos ou cofre; nao inicia workers,
nao coleta dados, nao grava arquivos e nao exige abrir telas. Configuracoes
e telemetrias continuam sendo mantidas pelos leitores existentes.

Codigo de saida 0 significa que todos os leitores estao habilitados, com
telemetria recente e estado preparado, sem diagnostico ativo. Codigo 1 exige
examinar `dominios_a_verificar`; pode indicar leitor desabilitado ou status
ausente, vencido ou invalido. Nao autoriza ativacao ou reinicio automaticos.

Contagens sao cumulativas desde o inicio do processo, por superficie, e nao
representam equipamentos distintos. Fallback nao e automaticamente falha:
pode preservar manutencao, inatividade, edicao recente ou outra evidencia local.
Superficie sem uso observado nao e falha e nao exige navegacao manual.

Esta verificacao e de prontidao e uso observado, nao de equivalencia atual de
conteudo com o banco. Para um dominio com problema, usar sua auditoria propria
com `--check-database` quando disponivel. Nao somar os totais legados do leitor
com seus totais por superficie, pois representam as mesmas projecoes.

O resultado nao afirma migracao integral do Sentinel. Permanecem separados:
escrita e aprovacoes, historicos e relatorios fora dos escopos preparados,
telemetria de hipervisores/hardware, transmissoes WLAN e interferencia derivada,
associacoes nao aprovadas e fontes restritas. VM e certificados ainda nao
ganham sincronizacao automatica por este comando. Os arquivos de status sao
lidos sequencialmente, sem captura atomica entre leitores.
