# AlertAD — Correlação experimental de falhas

Implementação local de 30/11/2026. Estado: analisador offline funcional, com testes
e avaliação de capturas. Não integrado à contagem principal, ao worker, aos
limites de detecção ou às mensagens. Não exige migração do banco.

## O que o resultado significa

O número de tentativas correlacionadas é uma estimativa por pares de evidências.
Não é um número comprovado de logins únicos. Os campos atuais não fornecem um
identificador comum obrigatório entre os eventos. Os eventos originais e suas
contagens permanecem intactos.

O 4776 representa validação NTLM e o 4771 falha na pré-autenticação Kerberos.
As documentações descrevem eventos e campos, não garantem uma associação de
um para um entre IDs: [4776](https://learn.microsoft.com/en-us/previous-versions/windows/it-pro/windows-10/security/threat-protection/auditing/event-4776)
e [4771](https://learn.microsoft.com/en-us/previous-versions/windows/it-pro/windows-10/security/threat-protection/auditing/event-4771).
As regras abaixo são decisões conservadoras deste projeto, sujeitas à homologação.

## Regras implementadas

- Somente falhas 4625, 4776 e 4771. Sucessos e negociação ficam fora da estimativa.
- 4625 deve ser logon de rede, tipo 3, e informar explicitamente NTLM ou Kerberos.
  Pacote ausente ou Negotiate não determina o protocolo e não autoriza o par.
- Um grupo contém no máximo um 4625 e uma validação: 4776 para NTLM, 4771 para
  Kerberos. Nunca une diretamente 4771 e 4776 ou dois eventos do mesmo ID.
- Mesma conta e pelo menos uma origem compartilhada: IP normalizado ou estação.
  Se os dois eventos informam IPs diferentes ou estações diferentes, não associa.
  Não usa DNS, aproximação de nomes, IP do DC ou mapa inferido IP/estação.
  Loopback sozinho não identifica uma origem compartilhada entre eventos.
- Motivo de falha equivalente. Códigos NTSTATUS específicos são comparados;
  `0xC000006D` sozinho é genérico e insuficiente. No Kerberos, a primeira versão
  associa apenas `0x18` à rejeição de senha. `0x12` não é reduzido a uma causa única.
- Diferença absoluta de horário dentro da janela; horário de chegada não participa.
- Os dois eventos precisam ter um único parceiro possível em todo o conjunto.
  Não escolhe o mais próximo, não usa agrupamento encadeado e não resolve ambiguidade
  removendo primeiro outros pares. Eventos isolados/ambíguos continuam separados.
- Buckets com mais de 64 validações candidatas para um 4625 são recusados por
  inteiro, inclusive quando há outro campo compartilhado. É uma proteção de custo
  e de ambiguidade, não um limite que descarta eventos originais.
- Reexecução e mudança da ordem de chegada produzem os mesmos grupos para o mesmo
  conjunto. Chaves de grupo incluem versão, janela e chaves dos eventos. Um evento
  adicional pode invalidar um par anteriormente aparente; por isso a primeira
  versão não toma decisões online nem dispara alertas com esses grupos.
- Duplicação exata de chave é contabilizada separadamente. Mesma chave com campos
  de correlação conflitantes interrompe a análise, sem escolher um registro.

## Execução local

```powershell
& 'output/test-runtime/python311/python.exe' -B `
    scripts/analyze_alertad_correlation.py `
    --capture 'caminho-da-captura-correlacao.zip' `
    --output 'pasta-nova-do-resultado'
```

Entrada: captura `alertad-correlation-capture-v1`, com `metadata.json` e
`events.jsonl`, como as exportações de 30/11. Não usa a captura resumida de UI,
que removeu os identificadores de origem necessários. Não consulta o SQLite,
servidores, AD ou Graph. A saída contém JSON auditável com os pares, CSV numérico
das janelas e explicação em Markdown. O CLI registra SHA256 do ZIP de entrada.

Compara 5, 10, 50, 100, 500 e 1000 ms. Dez milissegundos é o parâmetro experimental
inicial, não uma janela validada para produção. Não selecionar a janela apenas
pela maior redução de contagem. Janela maior pode gerar menos pares por aumentar
a ambiguidade; o algoritmo não promete redução monotônica.

## Resultados locais nas capturas recebidas

| Captura | Falhas distintas | Janela | Pares estimados | Tentativas estimadas |
| --- | ---: | ---: | ---: | ---: |
| Conta de serviço, 26/11, 09h–12h Brasília | 49.918 | 5 ms | 1.745 | 48.173 |
| Mesma captura | 49.918 | 10 ms | 1.527 | 48.391 |
| Mesma captura | 49.918 | 50 ms | 187 | 49.731 |
| Cinco contas selecionadas por alertas | 400 | 10 ms | 0 | 400 |

Na janela de 10 ms da conta de serviço, redução estimada de aproximadamente 3,1%.
As capturas não demonstram que os pares correspondem a ações únicas reais. A maior
parte do volume permanece sem redução; isso não confirma nem descarta a causa no
FSSO. Aliases só são consistentes dentro da mesma captura. Ausência de origem,
diferenças entre relógios e histórico incompleto limitam as associações.

## Validação e continuidade

Doze testes do núcleo validam pares, protocolos, origens, motivos, conflitos,
limites, ambiguidade, alta densidade, ordem e replay. Quatro testes adicionais
validam leitura das capturas, reconciliação, integridade da origem, exportação,
execução do CLI e rejeição de formatos incompatíveis. Sem mensagens reais.

Antes de integrar ao monitor, validar pares com o responsável, usando tentativas
controladas em HML e logs dos consumidores. Decidir a janela com evidência e
comparar eventos brutos e estimativas em paralelo. Para processamento incremental,
definir tolerância de atraso/finalização, persistência, replay e tratamento de
pares invalidados por eventos posteriores. Não substituir limites de alerta nem
renomear a contagem como logins únicos antes dessas validações.
