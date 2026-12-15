# Descoberta automática das regionais do AD

A auditoria Windows usa a estrutura e as ACLs coletadas no AD para definir as regionais. A quantidade de filiais não fica fixada no código ou no modelo DOCX.

## Regra

1. Consultar toda a subárvore de `Regionais`, preservando todas as OUs na coleta.
2. Selecionar OUs com as três sub-OUs diretas `Computadores`, `Grupos` e `Departamentos`. Pastas adicionais são permitidas.
3. Incluir também OUs com regra Deny explícita para `GGS_Bloqueio_OU_*`, cobrindo exceções estruturais.
4. Excluir OUs técnicas e a raiz. Separar agrupadores que possuem outras regionais candidatas abaixo deles.
5. Deduplicar pelo DN completo. Associar todos os grupos locais de suporte; quando ausentes, consultar o ancestral mais próximo com delegação. O Corporativo é usado somente como alternativa, não como identificador de filial.
6. Associar o bloqueio explícito local ou o bloqueio do ancestral mais próximo. Uma regra no agrupador não é apresentada como herdada quando não há herança na filial.

São Paulo Matriz mantém suas sete evidências especiais. Agrupadores com bloqueios próprios recebem seções de evidências adicionais, sem serem contabilizados como filiais. Regionais com vários grupos de suporte recebem as evidências de cada grupo sob o mesmo título.

## Documento e execução

O original em `instance/access_review/modelos` é preservado. Uma cópia editorial adaptada é gerada em `dados/execucoes/ServidoresWindows/Modelo-Descoberto.docx`, dentro da instância da execução. Os textos e estilos dos blocos padrão e Matriz são reutilizados. O inventário registra DN, grupos, OU de origem e slots de cada tarefa.

O teste reduzido seleciona cinco regionais padrão, Matriz e os agrupadores relacionados. O completo usa todas as regionais descobertas e os agrupadores com evidências próprias. A consulta do AD é somente leitura.

## Proteções

- Coleta com falhas, ausência de associação confirmada ou de detalhes do grupo impede considerar a descoberta completa.
- Uma assinatura do plano impede retomar capturas quando as OUs, os grupos ou os slots mudaram.
- A remontagem usa a coleta preservada e exige a mesma assinatura. Evidências antigas, anteriores ao novo plano, exigem uma nova coleta Windows.
- Os artefatos operacionais e modelos gerados permanecem em `instance/`, excluída do Git.

## Verificação

```powershell
.\venv\Scripts\python.exe -B -m unittest tests.unit.access_review_ad_discovery_test -v
```

Os testes usam OUs, grupos e imagens fictícios. Eles não abrem credenciais, ADUC ou Server Manager. A navegação e as capturas reais continuam dependendo da sessão gráfica e precisam de homologação operacional.

## Inventário de servidores

A coleta inclui somente as árvores `Domain Controllers` e `Galaxia/Servidores`, incluindo seus níveis `Baseline/Homolog Baseline`. Não consulta servidores em pastas de computadores das regionais.

O coletor consulta os objetos atuais, agrupa pela localização no ADUC e adiciona os tópicos e imagens ao documento Windows. Antes de capturar, confere se os nomes esperados estão na lista nativa. O ADUC é maximizado no maior monitor e a captura inclui a barra de tarefas com data e hora. A rolagem gera imagens adicionais quando necessário.

A seção participa dos testes reduzido e completo e usa a mesma instância de ADUC do lote, encerrada ao final. Novos objetos nas duas árvores são incluídos sem cadastrar nomes de servidores no código.
