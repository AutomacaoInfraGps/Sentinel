# PR 14: integração da revisão de acessos com a main SQL

PR: https://github.com/RooseveltAndrade/Sentinel/pull/14

Autor: PauloSSS02. Head revisado: `d3ea49511cde83b835d333bf9d6d62d88a157bb7`.
Main integrada: `35b0fa4cfa5acece09f74501bf1e976b00ae0b36`.
Branch local: `codex/pr14-access-review-sql`.

O PR amplia o despacho pelo Automate, acrescenta seleção de servidores e progresso de captura e reorganiza documentos. Sua base antecede a ativação SQL da fila e do histórico. A integração conserva o PostgreSQL exclusivo já selecionado no Rigel, inclusive a retenção transacional de jobs e execuções. Não exige repetir a carga 052.

## Correções

- A seleção de servidores agora atravessa o contexto Python e a lista de variáveis permitidas do iniciador PowerShell da conta técnica. Lista vazia e seleção ausente mantêm seus significados, e entradas inválidas são recusadas antes da execução.
- A reorganização dos documentos confirma uma cópia e atualiza o índice antes de remover a origem. Uma falha ao salvar o índice mantém o download antigo disponível.
- A migração da área de coleta conserva a origem até salvar o novo caminho do job. Se o resultado SQL for incerto, preserva as cópias, registra o erro e evita substituir um destino existente. Esses casos exigem conferência das cópias antes de uma limpeza manual.
- O primeiro cadastro no cofre web por SID preserva as outras credenciais web legadas legíveis pela mesma conta. Cadastros simultâneos são serializados. Credenciais SQL, AD e a URL assinada do Automate não são copiadas. A opção explícita `--skip-legacy-import` atende uma conta nova sem acesso ao cofre antigo.
- Os pacotes portáteis incluem os módulos de persistência importados pelo código integrado, sem copiar seletores de backend ou segredos da instalação. As verificações de subprocessos toleram mensagens Windows em outra codificação.

## Validação local em 21/12/2026

- Regressão completa: `python -B -X utf8 -m unittest discover -s tests/unit -p 'access_review*_test.py'`: 411 testes, resultado OK, um ignorado.
- Após a proteção adicional da área de coleta: 38 testes de ciclo de vida e armazenamento SQL, resultado OK, um ignorado. Inclui falha de gravação antes e depois da confirmação do novo caminho.
- Seis regressões específicas do PR aprovadas: preservação e concorrência do cofre web, evento SQL e encaminhamento real da seleção pelo PowerShell com coletor substituído por fixture.
- `Testar-Progresso.ps1` e `Testar-ServidoresLocais.ps1`: aprovados com respostas sintéticas, sem consultas reais ao AD, rede ou desktop.
- `tools/previews/verify_access_review_ui.py`: aprovado em Edge headless com respostas sintéticas, incluindo seleção de servidores, histórico, downloads e métricas.

Os testes não executaram o fluxo cloud/PAD real nem uma coleta no Rigel. A publicação ainda precisa de uma revisão controlada no servidor para confirmar a integração com o ambiente real. A funcionalidade opcional de SharePoint permanece dependente de configuração e não foi ativada ou publicada durante esta revisão.

## Publicação da correção no PR existente

O trabalho está separado das alterações locais da main em:

`C:\Users\roosevelt.pimentel\Automacao\instance\reviews\pr14-access-review`

A integração usa um merge pendente, preservando o histórico do autor. As alterações da main preparadas nesse merge são esperadas. Antes do commit, confira o nome da branch e a ausência de conflitos; depois publique somente na branch do PR:

```powershell
Set-Location 'C:\Users\roosevelt.pimentel\Automacao\instance\reviews\pr14-access-review'
git branch --show-current
git diff --cached --check
git diff --name-only --diff-filter=U
git commit -m 'Integra main SQL e corrige execucao e preservacao de dados da revisao de acessos'
if ($LASTEXITCODE -ne 0) { throw 'Commit nao confirmado.' }
git push origin HEAD:feature/RevAcessos
if ($LASTEXITCODE -ne 0) { throw 'Publicacao nao confirmada.' }
```

Esse push atualiza o PR 14; não integra automaticamente a main nem atualiza o Rigel. Se a branch remota avançar, integre e revise os novos commits antes de publicar, sem force push. Depois da aprovação e integração do PR, faça o deploy com web e executor sem revisão ativa, preserve os seletores SQL existentes e confira uma execução e seus downloads. Não recrie ou recarregue o histórico já migrado.
