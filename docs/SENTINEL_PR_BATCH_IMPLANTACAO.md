# Lote de integracao dos PRs 9, 10, 11 e 12

Base de desenvolvimento: `10eaaad`. Referencias revisadas:

- PR 9: `28c2441ad5fe9002c71b3f7babbffa1f242ec3ed`.
- PR 10: `f9d94d2f974198ef65d4cee2a565f891b5974255`.
- PR 11: `d91d33ed16423d2e41140c3204c169dc511e3eaa`.
- PR 12: `f4ccc852dd8e399a6f28b298c391a2885cdb7dcb`.

## Correcoes de integracao

- O cache administrativo passa pela validacao SQL antes da classificacao Fortinet,
  inclusive na entrada da aba AD. Baseline e aprovacoes permanecem separadas.
- Avisos AD dos dois backends sao ordenados pelo instante UTC antes do limite de
  100. Datas invalidas nao descartam o feed; identidades nao sao fundidas.
- O teste de autorizacao da Revisao de Acessos usa o decorador real de tempos.
- A publicacao sintetica do AlertAD usa o mesmo relogio dos demais executores.
- A previa da Revisao de Acessos simula explicitamente a ausencia de execucao
  compartilhada e aguarda o fim das transicoes antes de medir contraste.
- A leitura AST do servidor permanece compativel com UTF-8 sem BOM.

## Validacao local e no Rigel

Usar o Python do ambiente, a partir da raiz da instalacao:

```powershell
python -B tools/manual/validate_pr_batch.py
```

O comando exporta o commit HEAD com git archive e executa a partir de uma copia
temporaria do codigo, sem instance, cofres, dados, caches ou configuracao real da
instalacao. Alteracoes nao commitadas da aplicacao nao fazem parte dessa copia.
O proprio validador em execucao pode conter a correcao de isolamento ainda nao
publicada. O hash do codigo validado e informado no inicio.

O comando usa dados sinteticos e diretorios temporarios. Nao inicia o worker
produtivo, nao consulta AD/equipamentos, nao envia mensagens e nao executa DDL ou
migracao. Testes nativos Windows exercitam apenas processos/arquivos sinteticos.
O frontend usa Node ou o runtime Node ja instalado com o VS Code; `--node` permite
informar outro executavel Node instalado. Nao instala dependencias automaticamente.

No Rigel sem Node/VS Code, executar somente as etapas Python ja separadas:

```powershell
python -B tools/manual/validate_pr_batch.py --stage engines --stage contracts --stage firewall
```

Essa execucao informa `complete_batch: false`; as verificacoes JavaScript e de
navegador devem ter passado no desenvolvimento antes da publicacao.

Com Playwright e Edge instalados, testes adicionais de navegador:

```powershell
python -B tools/previews/verify_access_review_ui.py
python -B tests/manual/certificate_inventory_ui.py
```

Certificados usa respostas locais interceptadas, sem coleta. A previa de Revisao
de Acessos usa APIs sinteticas e CSS/icones de CDN. Screenshots ficam fora do Git.
Esses testes nao comprovam permissao real de coleta nem substituem configuracao
das identidades Windows e dos cofres sob a conta executora.

## Implantacao

Publicar o lote revisado no desenvolvimento e atualizar o Rigel por fast-forward.
Nao executar as migracoes SQL 033 a 038 novamente e nao ativar o backend de VMs
por causa deste lote: sua carga e corte continuam em etapa separada.

A credencial dedicada do coletor de certificados precisa existir no cofre da
conta Windows da aplicacao. Usar o Python da instalacao e entrada interativa:

```powershell
python scripts/security/configure_certificate_collector.py --check
```

Se estiver ausente, cadastrar sem `--check`. Nao substituir um cadastro existente
sem confirmar a rotacao. Uma falha na coleta deve preservar o relatorio anterior.

AlertAD V2 continua opt-in: este lote nao configura tarefa, caminhos, escopo ou
envio Graph. Seu armazenamento SQLite proprio NAO foi migrado ao PostgreSQL.
Nao habilitar a V2 sem o roteiro de identidade, permissoes e operacao do modulo.

Revisao de Acessos utiliza novas entradas AD por identidade Windows e possui
requisitos PAD/RSAT/sessao grafica. Revisar tarefas e janelas ja existentes antes
da atualizacao; nao iniciar uma coleta real para validar apenas a implantacao.

Depois de reiniciar o web, aguardar `/healthz` HTTP 200 com prazo de inicializacao,
conferir a auditoria consolidada e manter o sino em SQL primario. A confirmacao de
saude HTTP nao comprova sucesso das coletas ou prontidao dos novos workers.
