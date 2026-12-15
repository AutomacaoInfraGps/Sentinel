# Observacoes Do Monitor De Admins

## Estado Atual

A baseline aprovada ja tem autoridade SQL propria (041). O resultado observado
pelo Monitor de Admins ainda usa `output/dashboard_admins_cache.json`, com
espelho operacional 016/017 e leitor opcional. Baseline e observacao nao sao a
mesma fonte: uma conta coletada nunca se torna aprovada por ser importada.

O caminho conhecido de escrita e `web_config.listar_admin_logins`, que chama
`_salvar_cache_dashboard('admins', ...)`. A atualizacao automatica de seguranca
tambem chama essa rota com `return_data=True`. A leitura anterior sustenta a
reconciliacao de contas; nao e apenas um cache descartavel de apresentacao.
Mapa/notificacoes, leitor SQL e publicador do espelho tambem precisam de adaptacao
antes da retirada do arquivo. Este levantamento nao afirma inventario completo
de todos os escritores externos.

## Regras A Preservar

- FGT: remocao so confirmada apos duas coletas validas consecutivas. Falha
  preserva contas anteriores e interrompe a sequencia de remocoes pendentes.
- FAZ: visibilidade incompleta preserva o conhecimento anterior; somente contas
  API visiveis nao comprovam exclusao das contas locais.
- FMG: ausencia de `consulta_valida` nao significa consulta atual bem-sucedida.
- `admins`, `novos`, `removidos` e `remocoes_pendentes` sao listas distintas.
  Nao normalizar/fundir contas nem transformar estados atuais em historico.
- Datas sem fuso permanecem textuais; nao atribuir fuso por conta da captura.
- `admin_eventos` precisa ser preservado, mas nao constitui trilha completa.
- Falha SQL no futuro modo exclusivo deve ser explicita, sem fallback JSON,
  aprovacao automatica ou substituicao do ultimo resultado por listas vazias.

## Auditoria Inicial

```powershell
& 'C:\Automacao\.venv31410\Scripts\python.exe' -B -X utf8 `
    'C:\Automacao\scripts\database\audit_admin_observation_source.py'
```

Somente leitura do arquivo selecionado. Nao importa o aplicativo, consulta SQL,
abre baseline, acessa DPAPI, executa coleta ou altera arquivos/configuracao.
Exibe contagens, tipos fixos e situacoes de listas/indicadores/datas; nunca
chaves de dispositivos, nomes, contas, motivos, eventos brutos ou segredos.
Campos desconhecidos sao contados, sem imprimir seus nomes ou descarta-los.
Nao ha digest de carga nesta fase: campos desconhecidos e dados de eventos
precisam de revisao antes de definir o payload persistente completo.

Codigo zero confirma que o arquivo foi lido, possui envelope reconhecido e nao
mudou entre as duas leituras; nao confirma prontidao para carga. Listas invalidas,
indicadores contraditorios ou campos desconhecidos permanecem no relatorio para
revisao. Nao ha snapshot atomico entre essas leituras e o coletor.

## Proxima Etapa

Revisar o resultado agregado do Rigel; preparar autoridade SQL transacional com
revisao, adaptar reconciliacao/leitores/publicadores e cobrir falhas de coleta,
concorrencia e commit. Somente depois fazer ensaio isolado e ativacao com backup.
Nao parar a web, aplicar DDL ou apagar JSON nesta etapa. Nenhuma nova credencial,
usuario PostgreSQL ou chave de recuperacao e necessaria para esta auditoria.
