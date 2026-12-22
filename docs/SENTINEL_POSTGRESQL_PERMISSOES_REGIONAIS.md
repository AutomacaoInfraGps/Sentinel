# Permissões regionais — levantamento para migração

## Estado desta etapa

O cadastro de vínculos de grupos a regionais ainda tem base estática em `regional_access.py`, complementada por três arquivos em `output/`: `regional_access_mappings.json`, `regional_access_discovered.json` e `regional_access_audit.json`. A origem das aprovações e exclusões não deve ser substituída por inferências do inventário AD.

O levantamento foi conferido no Rigel em 21/12/2026: base estática com 31 grupos e 44 vínculos; dois vínculos adicionais, uma exclusão, dois grupos aprovados e quatro eventos administrativos. Não foram encontrados campos desconhecidos, BOM ou duplicados exatos. Não houve consulta AD/SQL ou alteração de permissões.

O modelo 053 foi ativado no Rigel com carga de produção na revisão 1, conteúdo integral conferido e PostgreSQL exclusivo selecionado. O ensaio anterior dos consumidores chegou à revisão sintética 7 no isolado. A fila e o histórico da Revisão de Acessos já migrados em 052 permanecem fora de qualquer recarga.

### Retorno do corte e correção de desempenho em 22/12/2026

O retorno do Rigel confirmou a carga de produção na revisão 1, comparação integral, seleção `postgresql_exclusivo`, ausência de fallback JSON e HTTP 200 após reinício. Backup: `sentinel-20261222T103507279397Z.dump` (82 tabelas antes de aplicar 053); cópia restrita em `E:\Sentinel\PostgreSQL\backups\regional-access-cutover-20261222_073505_566`. O escopo e o CRUD no navegador continuam precisando de conferência; abrir a página com administrador não comprova isoladamente o escopo de todas as contas.

Após o corte foram relatados login/navegação/sino lentos. O cálculo de escopo era chamado repetidamente nos filtros por registro, abrindo uma conexão/leitura de permissões por operação. Agora leituras reutilizam um snapshot somente dentro da mesma requisição HTTP, identificado pelo objeto de requisição e pela fonte; não há TTL ou reutilização entre requisições/usuários. Escritas continuam lendo SQL novo, usam CAS e descartam o snapshot antes/depois, inclusive se falharem. Fora de HTTP não há cache entre operações. A etapa `regional_access_sql` fica registrada no Server-Timing e nos avisos de desempenho existentes.

O checklist tinha uma falha independente: `replication_errors_list` só era definida no caminho HTML legado e era usada também no caminho SQL. Passa a usar a lista de erros do relatório SQL, mantendo os indicadores e escapando a apresentação. A configuração UTF-8 deixa de destacar os buffers de stdout/stderr, preservando os handlers de logging criados antes pelo aplicativo. A aplicação dessas correções exige atualização do código e reinício da web, sem repetir a migração de permissões. O ganho de tempo e a conclusão do checklist ainda precisam ser conferidos no Rigel.

Passaram 169 testes locais: 76 verificações reutilizam uma leitura de permissões na requisição, nova requisição vê revogação mesmo com contexto de aplicação compartilhado, escrita/falha invalida o snapshot, CLI não reutiliza leituras e handlers de log continuam funcionando. A regressão cobriu também mapas, notificações, inventário, relatórios de replicação e autorização HTTP.

Os logs do Rigel após essa correção confirmaram permissões em cerca de 0,2–0,3 s nas amostras recentes, mas notificações em 6–23 s, projeção de servidores chegando a 10 s e uma listagem de regionais chegando a 48 s. Esses tempos de etapas são inclusivos e não devem ser somados como etapas independentes. O login registrado em 5,8 s tinha somente 0,28 s em permissões; a causa do restante ainda exige detalhamento.

A revisão seguinte elimina leituras repetidas do inventário publicado de firewalls por regional na mesma requisição, devolvendo cópias independentes e invalidando após escrita/falha. A conectividade deixa de copiar o lote completo para procurar cada servidor: o snapshot validado permanece privado e somente a observação retornada é copiada. A seleção da fonte é consistente na mesma requisição/lote; o caminho de escrita revalida o modo e a revisão. Não há TTL global ou reutilização entre requisições. Fora de HTTP, a leitura de firewalls continua fresca; a conectividade pode usar seu lote explícito já existente.

As métricas novas `sql_credential`, `sql_connect`, `firewall_snapshot` e `login_ad` separam cofre, abertura de conexão, leitura do inventário publicado e consulta nativa de autenticação. Não registram credenciais, parâmetros, nomes ou conteúdo do SQL. O código de autenticação não muda a verificação de usuário ou grupos. A redução dos tempos reais no Rigel ainda precisa de conferência após atualizar/reiniciar a web.

Passaram 204 testes locais nessa revisão, incluindo uma leitura publicada para 49 chamadas de firewalls, uma validação de configuração e um snapshot SQL para 77 projeções de servidores, cópia independente da evidência retornada, revalidação do modo em escritores, isolamento entre requisições, invalidação após falha e métricas sem senha. Para coletar os logs no PowerShell sem expressões regulares, use `Select-String -SimpleMatch -Pattern '[performance]','[regionais]'`.

## Conferência no Rigel

Depois de publicar e atualizar o código, execute pela conta do backend:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ine 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    $py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
    & $py -B -X utf8 scripts/database/audit_regional_access_source.py
    if ($LASTEXITCODE -ne 0) { throw 'Levantamento nao confirmado. Envie somente o retorno sanitizado.' }
}
```

O comando lê a atribuição literal `GROUP_REGIONALS` via AST, sem importar o módulo nem `config.py`. Nos arquivos existentes, conta vínculos adicionais, exclusões, duplicados exatos, sobreposições, grupos descobertos por estado, formatos das datas e eventos administrativos por ação. Valores desconhecidos são contados em categorias fixas; nomes, grupos, códigos, autores e IPs não são exportados.

Arquivos ausentes são informados como ausentes, sem criá-los. Isso não comprova que o cadastro está vazio ou já migrado. Arquivo inválido, chaves duplicadas, tamanho excessivo, falha de leitura ou redirecionamento por link/junction impedem confirmar a leitura correspondente. Campos desconhecidos exigem revisar o modelo antes da futura carga.

O resultado também informa a presença de BOM UTF-8: o leitor legado usa UTF-8 sem remoção de BOM e pode ignorar esse conteúdo. Um arquivo lido pelo auditor não deve ser promovido a autorização efetiva sem conferir o uso real pelo aplicativo.

Não há consultas PostgreSQL/AD, acesso a credenciais, importação do aplicativo, execução de jobs ou gravação de arquivos. As fontes são lidas separadamente e podem mudar entre leituras; o resultado não é um snapshot atômico nem comprova a fonte efetiva do processo web. Uma cópia congelada e a conferência dos leitores/escritores serão etapas próprias.

O histórico administrativo atual retém no máximo mil eventos. A contagem observada não comprova histórico completo de todas as alterações anteriores.

## Simulação da carga sem banco

Depois de atualizar o código no Rigel, pela conta do backend:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ine 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    $py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
    & $py -B -X utf8 scripts/database/simulate_regional_access.py
    if ($LASTEXITCODE -ne 0) { throw 'Simulacao nao confirmada. Envie o retorno.' }
}
```

A simulação lê os três arquivos e a base literal sem importar o aplicativo, valida o modelo e repete a leitura integral para detectar alterações entre as duas passagens. Arquivos ausentes, conteúdo com BOM que o leitor legado ignora, chaves duplicadas, campos desconhecidos ou formato incompatível interrompem a preparação. Isso ainda não é uma cópia congelada nem um snapshot atômico entre fontes.

Os conjuntos da base estática são ordenados para criar listas determinísticas; a fonte não declara ordem para conjuntos. As listas originais dos arquivos, inclusive eventos, são preservadas sem fusão, normalização, exclusão de duplicados ou alteração das datas textuais.

O digest público inclui vínculos, estados e datas, mas exclui ator, nome exibido e IP dos eventos. Ele não substitui a comparação integral das fontes: esses metadados continuam preservados na carga e deverão ser conferidos na cópia congelada e no retorno SQL. O resultado não exporta grupos, códigos, atores ou IPs em claro.

O repositório guarda o conjunto completo em um único documento JSONB versionado, para atualizar vínculos, exclusões, descobertas e auditoria na mesma transação. Usa revisão esperada para recusar concorrência obsoleta, valida todo o estado lido de volta e admite verificação das fontes antes de confirmar a inicialização. Não há grants públicos nem autorização SQL para apagar a autoridade pelo coletor.

Não execute `053_regional_access_repository.sql` diretamente em produção. Os ensaios da carga e dos consumidores foram confirmados; a aplicação em produção deve seguir a ativação controlada descrita ao final.

## Ensaio isolado com rollback

A simulação foi confirmada no Rigel: 31 grupos/44 vínculos na base, dois vínculos adicionais, uma exclusão, dois grupos aprovados e quatro eventos administrativos. Digest revisado: `1a7da3ee5fda54fe47c9fce58ba33ae39223bea1a33bad347d9fa6d74e284bdc`.

Na mesma conta Windows da tarefa web, execute:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\rehearse_regional_access.ps1' `
        -ExpectedDigest '1a7da3ee5fda54fe47c9fce58ba33ae39223bea1a33bad347d9fa6d74e284bdc'
}
```

Os utilitários PostgreSQL pedem a senha SQL de `sentinel_admin`, que administra o banco isolado. A carga usa a credencial `sentinel_collector` já existente no DPAPI da conta atual. Nenhum segredo deve ser enviado no retorno.

O script verifica a instância Sentinel na porta 5433, cria uma pasta sem herança de ACL (conta atual, SYSTEM e Administradores), salva um dump e congela as quatro fontes em uma cópia agregada restrita. A cópia inclui os autores e IPs para comparação integral, mas esses valores não aparecem no relatório. O digest esperado detecta mudança na projeção pública; não autentica esses campos privados nem substitui a comparação integral. As duas passagens de leitura não são um snapshot atômico entre os arquivos; a web continua ativa.

O dump é restaurado com seus proprietários e ACLs em um banco novo `sentinel_regional_access_rehearsal_<data_hora_milisegundo>`, sem CONNECT para PUBLIC. O schema 053 é aplicado somente nele. A inicialização compara o conteúdo integral retornado pelo INSERT e relê a cópia antes de sair da transação; todas as conexões de ensaio fazem rollback e close, sem entrar no contexto de conexão que confirmaria a transação. Uma nova conexão confirma que a autoridade continua vazia. Os fingerprints de todas as tabelas de aplicação do banco isolado devem coincidir antes/depois.

Não há `--apply` neste utilitário. O schema e a restauração são confirmados no banco isolado; `commit_dados_executado: false` refere-se à carga ensaiada. Produção, leitores, escritores, regras de acesso e arquivos originais continuam intactos. O banco isolado, dump e cópia são mantidos para diagnóstico. Se houver interrupção, envie a etapa e o retorno sanitizado; não repita a carga automaticamente.

O ensaio nativo foi confirmado no Rigel em 21/12/2026: conteúdo integral retornado confere, rollback confirmado, autoridade vazia após rollback e 83 tabelas preservadas. Banco mantido: `sentinel_regional_access_rehearsal_20261221_164001_215`; backup e cópia em `E:\Sentinel\PostgreSQL\backups\regional-access-rehearsal-20261221_164001_215`. Produção não ativada. A preparação anterior passou 57 testes locais, inclusive ACL real em arquivos temporários sintéticos.

## Integração dos consumidores — preparada, sem ativação

`services/regional_access_storage.py` mantém uma cópia consistente por operação, com base, vínculos, exclusões, descobertas e auditoria da mesma revisão SQL. `regional_access.py` conserva as regras de normalização, precedência, grupos administrativos e escopo. Quando selecionado, o backend não lê/escreve os três JSONs nem usa a base estática como fallback. Sob falha SQL, até o cálculo de escopo de um grupo com visão completa é interrompido; não há ampliação de acesso.

O formulário administrativo envia alteração e autor para `change_group_mapping`. Adição, remoção, restauração ou edição e seu evento são salvos em uma única atualização com revisão esperada. Conflito concorrente e falha de auditoria não gravam uma alteração parcial. Escritores administrativos individuais sem a transação externa são recusados no modo SQL. Descobertas continuam pendentes e não concedem acesso; a retenção atual de mil eventos é preservada.

Sem os dois arquivos de seleção, o comportamento legado continua ativo. Uma seleção parcial, inválida ou fora do Rigel de produção é recusada. Os arquivos são `instance/regional-access-storage.json` (`{"backend":"postgresql"}`) e `instance/regional-access-sql-only.json` (`{"version":1}`). **Não os crie manualmente**: o script de ativação prepara backup, carga e conferência antes de selecioná-los.

Antes da ativação, execute os consumidores reais com dados sintéticos na autoridade vazia do banco isolado já conferido:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    $py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
    & $py -B -X utf8 scripts/database/rehearse_regional_access_consumers.py `
        --database sentinel_regional_access_rehearsal_20261221_164001_215
    if ($LASTEXITCODE -ne 0) { throw 'Ensaio nao confirmado. Preserve o banco e envie o retorno.' }
}
```

Esse segundo ensaio confirma dados sintéticos apenas na tabela 053 do banco isolado. Recusa autoridade já inicializada, confere as outras tabelas antes/depois e mantém o resultado para diagnóstico. Usa o DPAPI SQL existente, não pede a senha administrativa, não consulta AD, não cria flags e não muda a fonte da web. Se falhar, não repita automaticamente no mesmo banco: parte dos dados sintéticos pode já estar confirmada. Esse ensaio tem commits sintéticos; ele é diferente do teste anterior de rollback da cópia real.

A integração passou duas baterias locais de regressão (111 e 128 testes, com sobreposição) envolvendo as permissões legadas, autenticação com consultas simuladas, filtros de mapas, alertas e segurança da Revisão de Acessos. O conjunto específico cobre também seleção parcial ou `null`, isolamento do contexto, precedência entre exclusão e vínculo adicional, retenção, autoria obrigatória, conflito concorrente, falha de commit e respostas HTTP 403/409/503. O resultado nativo dos consumidores está registrado abaixo.

### Retomada conferida da revisão sintética 5

A primeira execução dos consumidores interrompeu com código `indisponivel`, sem etapa interna suficiente para identificar a causa. As conferências posteriores no Rigel confirmaram leitura das 83 tabelas e base sintética na revisão 5. A edição C para D foi reproduzida com a conexão de rollback obrigatório e confirmou `estado_integral_preservado: true`, revisão 5. A falha original não se reproduziu; sua causa não está estabelecida. Isso não é confirmação da ativação nem conclusão do ensaio dos consumidores.

O utilitário agora aceita `--resume-revision 5`. Antes de gravar, confere a revisão e todo o conteúdo esperado do checkpoint: base, vínculo C, exclusões vazias, descoberta pendente, aprovação C e os três eventos add/delete/restore com autores e metadados sintéticos. Apenas timestamps válidos dos campos conhecidos podem variar. Um ator, IP, vínculo, estado, ordem de evento ou campo inesperado interrompe a retomada. O digest público não substitui essa comparação.

Esta retomada não repete inicialização, descoberta, adição, exclusão ou restauração. Executa a edição, falha sintética de auditoria, disputa entre conexões e verificações finais. Uma revisão concorrente diferente de 5 é recusada antes do save ou pelo CAS. As outras tabelas são comparadas entre o início e o fim desta execução; isso não constitui uma comparação retroativa com o início do ensaio interrompido.

No mesmo banco isolado já conferido, pela conta do backend:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    $py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
    & $py -B -X utf8 scripts/database/rehearse_regional_access_consumers.py `
        --database sentinel_regional_access_rehearsal_20261221_164001_215 `
        --resume-revision 5
    if ($LASTEXITCODE -ne 0) { throw 'Ensaio nao confirmado. Preserve o banco e envie o retorno.' }
}
```

O resultado esperado é revisão final 7 e `retomado_da_revisao: 5`. A seleção da produção permanece intacta. Em caso de falha, o JSON identifica a etapa interna e uma cadeia limitada de tipos de exceção e SQLSTATE, sem mensagens, consultas ou conteúdo privado. Não repita automaticamente se o banco avançar para 6 ou 7.

A retomada e o diagnóstico passaram testes locais com modelo transacional, incluindo rejeição de revisão divergente, alteração de autoria com digest público equivalente, nova revisão entre validação e edição e ausência de mensagens privadas no diagnóstico. A execução nativa foi posteriormente confirmada na revisão 7.

## Ativação controlada — preparada após o ensaio nativo

A retomada foi confirmada no Rigel: revisão final 7, checkpoint integral validado, leitores/base SQL, edição e auditoria, descoberta sem concessão de acesso, falha de auditoria, disputa entre conexões e indisponibilidade sem fallback. As outras tabelas foram preservadas entre início e fim da retomada. As regras de produção e o AD permaneceram inalterados; os dados sintéticos estão somente no isolado.

`activate_regional_access.ps1` confere a conta da tarefa web, elevação, fonte revisada integral e ausência do schema 053 em produção. Faz backup atual pelo mecanismo existente (com DPAPI), verifica a integridade do dump/manifesto, pausa a web e congela as fontes em pasta restrita. Só então aplica 053, inicializa uma autoridade vazia, relê o conteúdo completo e seleciona o backend. Após reiniciar, exige HTTP 200 e nova conferência SQL. O backup novo tem integridade conferida; isso não significa que sua restauração tenha sido testada de novo.

No PowerShell **elevado**, na conta do backend, com outros escritores de permissões pausados:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    if ($env:COMPUTERNAME -ne 'RIGEL') { throw 'Execute no Rigel.' }
    Set-Location 'C:\Automacao'
    git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) { throw 'Atualizacao falhou.' }
    & '.\scripts\database\activate_regional_access.ps1' `
        -ReviewedSource 'E:\Sentinel\PostgreSQL\backups\regional-access-rehearsal-20261221_164001_215\permissoes-regionais.json' `
        -ExpectedDigest '1a7da3ee5fda54fe47c9fce58ba33ae39223bea1a33bad347d9fa6d74e284bdc'
}
```

O script apresenta as contagens e pede `ATIVAR SQL`. A senha solicitada pelo psql é a senha SQL de `sentinel_admin`, somente para o schema 053. A carga e o backup usam o DPAPI SQL existente. Não há mudança de usuários, grupos ou permissões no AD; as regras migradas preservam o escopo anterior do Sentinel.

Mudança em qualquer conteúdo privado da cópia revisada, mesmo com digest público igual, interrompe a preparação. A seleção só ocorre após comparação integral da cópia, fontes atuais e autoridade SQL. Os JSONs originais são preservados como legado, mas deixam de ser consultados pelo caminho operacional selecionado; não há fallback. Não se apagam arquivos ou dados de outros módulos.

Se falhar antes de tentar a carga e sem flags, o script pode reiniciar a fonte anterior. Depois de qualquer tentativa de carga, não reinicia o legado automaticamente, não remove flags e não repete a inicialização. Preserve o diretório `regional-access-cutover-...` indicado e envie a etapa/retorno. A opção `-Retomar -BackupDirectory <diretorio>` somente confere uma autoridade já confirmada contra a cópia restrita e conclui a seleção/reinício; nunca executa `--apply` ou DDL. Destino vazio ou estado diferente interrompe a retomada para revisão.

Depois da ativação, a conferência somente de leitura é:

```powershell
$py = Join-Path 'C:\Automacao' '.venv31410\Scripts\python.exe'
& $py -B -X utf8 'C:\Automacao\scripts\database\cutover_regional_access.py' --check-database --require-selected
```

Essa conferência não lê o cadastro JSON. HTTP 200 e autoridade válida não provam o escopo de uma sessão no navegador: a página de permissões, o escopo por regional e uma edição administrativa ainda precisam de conferência visual após o corte. A ativação em produção não foi executada durante o desenvolvimento.

A preparação da ativação passou 98 testes locais, incluindo o fluxo PowerShell real com fronteiras de SQL, tarefas e serviço substituídas por simulações. Cobriu ordenação backup/parada/captura/carga/seleção/reinício, retomada sem INSERT, destino vazio na retomada, falhas antes/depois da tentativa de carga, preservação das flags sob falha HTTP e comparação de autoria/IPs que não entram no digest público. Nenhum desses testes ativou produção.

## Contratos para as próximas etapas

- Preservar a base estática, os vínculos adicionais e as exclusões separadamente, sem fundir nomes ou códigos por semelhança.
- Conservar a precedência atual: exclusões removem vínculos da base e um vínculo adicional pode prevalecer sobre a exclusão do mesmo par. A migração não deve mudar essa regra sem decisão explícita.
- Manter grupos descobertos, aprovação, datas e autores sem converter descoberta em autorização.
- Preservar as permissões de gerenciamento e o escopo de leitura. Indisponibilidade SQL não pode ampliar acesso ou restaurar silenciosamente uma lista antiga.
- Tornar alterações de vínculo e seus eventos administrativos consistentes em transação. Ensaiar com dados sintéticos e cópia isolada antes de qualquer ativação.

AlertAD V1/V2, estado da manutenção AD, artefatos da revisão, detalhes de replicação, SofIA e demais configurações continuam no escopo integral. Somente contatos SLA no Excel compartilhado e segredos DPAPI são exceções autorizadas.

## Validação local em 21/12/2026

Passaram 39 testes do levantamento de fontes, classificação de persistências, auditoria consolidada e conferência da migração 052. Incluem ausência de arquivos, dados malformados, chaves duplicadas, campos desconhecidos, BOM, datas, recusa de links/junctions e preservação dos arquivos e dos dados sensíveis.

O levantamento estático atualizado examinou 363 fontes Python/JS rastreadas, sem falhas de leitura/parse; as ocorrências são candidatas, não contagens de bases ativas. A auditoria consolidada agora inclui 052 e passa de 15 para 16 fronteiras, sem reativação ou recarga. A conferência dos adaptadores SQL foi local e simulada; a nova consulta consolidada SQL ainda precisa de execução no Rigel. As três fontes reais de permissões foram conferidas conforme o resultado registrado no início deste documento.

Após o retorno do levantamento real, passaram 40 testes do modelo, simulação, auditoria de fontes e inventários consolidados. A fronteira SQL foi simulada: cobriu comparação integral, revisão concorrente, destino divergente, rollback, retorno de conteúdo divergente e regra pura legada de precedência. A simulação recusou mudanças entre leituras, BOM, fontes ausentes e campos desconhecidos. Nenhum teste local aplicou o schema ou conectou ao banco real.
