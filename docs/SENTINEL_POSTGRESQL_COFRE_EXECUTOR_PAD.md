# PostgreSQL do PAD com identidade Windows própria

O backend executa como `GALAXIA\admin.pimentel`, enquanto a sessão real do PAD executa como `GALAXIA\validacao.regional`. O executor usa a mesma autoridade PostgreSQL da fila e do histórico, mas precisa de uma credencial DPAPI protegida para a sua própria identidade Windows. O wrapper PAD não altera a conta do processo.

São duas identidades diferentes: a conta Windows protege o segredo local; o login PostgreSQL permanece `sentinel_collector`, no banco `sentinel`, em `127.0.0.1:5433`. A senha de cadastro é a senha SQL desse login. Não é a senha Windows de `validacao.regional` nem a senha SQL de `sentinel_admin`.

## Seleção do cofre

O leitor comum de conexões procura `.credentials/postgresql/<SID-atual>/secrets.json`. Se esse arquivo existe, usa exclusivamente essa credencial. Erros de acesso, DPAPI, formato ou referência ausente não acionam o cofre legado. Se o arquivo próprio não existe, mantém o leitor legado para preservar o backend e os serviços existentes.

O cadastro escreve somente a referência `sentinel/postgresql/collector/password` no arquivo do SID atual. Não copia o cofre do backend, não exporta senhas, não altera o usuário SQL ou suas permissões e não muda flags de backend. O cadastro verifica primeiro a autenticação SQL com uma conexão somente leitura. Depois de gravar o segredo, relê o cofre pelo leitor usado pela aplicação e confere a identidade SQL e o acesso de leitura à autoridade de histórico 052.

## Aplicação no Rigel após publicar esta correção

1. Na sessão administrativa, prepare somente a pasta da conta executora. O script concede Modify à conta nessa pasta e FullControl a SYSTEM/Administradores. Não altera a ACL do cofre do backend ou concede acesso ao diretório pai para a conta executora.

```powershell
Set-Location 'C:\Automacao'
& '.\scripts\database\initialize_executor_sql_vault.ps1' -WindowsAccount 'GALAXIA\validacao.regional'
```

Se a pasta já existe, o script para para permitir conferir suas permissões; não substitui ACL existente automaticamente. Não remova o cofre nem conceda permissões gerais para contornar uma falha.

2. Na sessão Windows de `GALAXIA\validacao.regional`, com perfil carregado, abra um PowerShell interativo e cadastre a senha SQL. O comando recusa outra identidade antes de solicitar a senha. A entrada usa `getpass`; não cole a senha em argumentos ou no chat.

```powershell
Set-Location 'C:\Automacao'
$py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
& $py -B -X utf8 scripts/database/configure_executor_sql.py --register --expected-account 'GALAXIA\validacao.regional'
```

Se essa referência própria já estiver cadastrada, o padrão não a substitui. Uma atualização deliberada usa `--register --replace-existing` e valida a nova senha antes de gravá-la.

3. Na sessão real que executa o PAD, confira somente leitura, usando o mesmo Python do fluxo:

```powershell
Set-Location 'C:\Automacao'
$py = Join-Path (Get-Location).Path '.venv31410\Scripts\python.exe'
& $py -B -X utf8 scripts/database/configure_executor_sql.py --check --expected-account 'GALAXIA\validacao.regional'
```

O retorno deve conter `operacao_confirmada: true` e `conexao_e_historico_sql_confirmados: true`. Isso comprova acesso de leitura nessa conta e nesse processo; ainda não comprova uma revisão completa. A mesma conferência pode ser executada no backend com `--expected-account 'GALAXIA\admin.pimentel'`, sem registrar outra credencial.

Retornos de falha identificam a etapa sem expor mensagens brutas, nomes de tabelas com dados ou senhas. O campo `cofre_sql_da_conta_gravado: true` junto a uma falha posterior significa que o segredo foi cadastrado, mas a conferência do histórico não terminou; preserve o arquivo e use `--check` para investigar.

4. Depois das conferências nas duas contas, inicie uma revisão nova pelo Sentinel e acompanhe seu histórico. Não reaproveite manualmente o ID cuja reserva expirou, não repita a carga SQL e não restaure SQLite. O novo processo iniciado pelo PAD carrega o leitor atualizado; o backend pode ser reiniciado pelo procedimento normal quando não houver revisão ativa.

## Limites da verificação local

A correção foi preparada em branch isolada sobre a main `250c33a3e547f6a7144bc685645f88963db6fef9`. Os testes locais usam conexões e identidades simuladas. A sintaxe do script de preparação foi conferida sem executar ACLs. O cadastro real, as permissões de pasta e a conexão da conta `validacao.regional` no Rigel precisam ser comprovados pelos comandos acima; nenhuma senha ou identidade dessa sessão está disponível no desenvolvimento.

Em 21/12/2026 passaram 66 testes direcionados de seleção de cofre, cadastro, conexão, backup e persistência SQL. A regressão de revisão de acessos terminou com 412 testes, resultado OK, um ignorado. As alterações locais de homologação no checkout original foram preservadas.

Uma futura troca da senha SQL exige atualizar deliberadamente os cofres das contas que usam esse login. Não há sincronização automática entre cofres DPAPI nem cópia de credenciais entre identidades.
