# AlertAD V2 — validar o leitor local do Windows

## Resultado confirmado em 03/12/2026

O usuário executou o diagnóstico no Rigel e retornou `status=OK`: limite nativo
31, página histórica com 31 eventos, página recente com zero eventos, snapshot
não vazio e duração de 1,125 segundo. Confirmados `database_opened=false`,
`worker_started=false` e `messages_sent=false`. O zero recente é compatível com
nenhuma chegada entre o snapshot e a consulta seguinte. Essa amostra não comprova
carga sustentada ou recuperação contínua. A execução com bancos da V2 é uma
validação separada, descrita em `ALERTAD-V2-HML-LIMITADA.md`.

## Objetivo e limite

Confirmar no Rigel o contrato real de leitura de `ForwardedEvents`, antes de
continuar a integração operacional da V2. A implementação foi validada com APIs
falsas e subprocessos de teste; isso não comprova o comportamento do canal real.

Este procedimento não instala nem executa um worker. Não abre banco, configurações
de produção ou inventário de contas. Não consulta AD, Fortinet ou servidores
remotos e não usa Graph. A única leitura real é o Event Log local. O resultado
mostra apenas quantidades, duração e códigos de diagnóstico; XML, bookmarks,
contas, IPs e nomes de máquinas não são impressos ou exportados.

## Preparar arquivos

Copiar a pasta atualizada `services/alertad_v2` do workspace para
`C:\AlertAD-Test\v2`. A estrutura deve resultar em:

```text
C:\AlertAD-Test\v2\scripts\probe_windows.py
C:\AlertAD-Test\v2\src\alertad_v2\windows_source.py
C:\AlertAD-Test\v2\src\alertad_v2\isolation.py
```

É uma cópia isolada para diagnóstico, não substituição de `C:\AlertAD-Test\app`
nem de componentes produtivos. O ambiente Python existente da HML precisa ter
pywin32, como o leitor anterior. O procedimento não instala dependências.

## Executar no Rigel

Usar uma sessão com leitura do canal local, sem alterar identidade ou permissões:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $pythonV2 = 'C:\AlertAD-Test\app\.venv\Scripts\python.exe'
    $probeV2 = 'C:\AlertAD-Test\v2\scripts\probe_windows.py'

    foreach ($arquivoV2 in @($pythonV2, $probeV2)) {
        if (-not (Test-Path -LiteralPath $arquivoV2 -PathType Leaf)) {
            throw "Arquivo necessario nao encontrado: $arquivoV2"
        }
    }

    & $pythonV2 -B $probeV2
    $resultadoV2 = $LASTEXITCODE
    if ($resultadoV2 -ne 0) {
        throw "Diagnostico terminou com codigo $resultadoV2. Traga o JSON exibido; nao altere banco, checkpoint ou tarefa."
    }
}
```

Não é preciso parar ou reiniciar a tarefa da HML para esta leitura. O diagnóstico
faz um snapshot, lê até 31 eventos do início retido do recorte e até 31 após o
marco recente. Usa subprocesso com prazo de resposta de dez segundos por operação
e termina sozinho. Não precisa aguardar uma janela de 15 minutos.

## Interpretar

- `status=OK`: as chamadas do diagnóstico funcionaram. Não é aceite de carga,
  recuperação integral, cobertura dos DCs ou operação contínua.
- `status=coverage_gap`: o recorte mudou ou uma posição deixou de estar retida;
  não deve ser interpretado como ausência de eventos.
- `status=source_unavailable`: leitura ou subprocesso falhou. O objeto `reader`
  traz o motivo sanitizado e o estado do processo.
- Contagem recente zero pode ser normal: são somente os eventos posteriores ao
  marco feito no início do próprio diagnóstico.

Trazer somente a saída JSON. Não trazer XML, bancos, inventários ou credenciais.

As chamadas e o uso de seek/bookmark seguem os contratos oficiais de
[EvtSeek](https://learn.microsoft.com/en-us/windows/win32/api/winevt/nf-winevt-evtseek)
e [EvtNext](https://learn.microsoft.com/en-us/windows/win32/api/winevt/nf-winevt-evtnext).
O limite nativo 31 é uma escolha inicial da bancada baseada na investigação da
HML; não é limite documentado da API nem demonstra a causa raiz do erro 1734.
