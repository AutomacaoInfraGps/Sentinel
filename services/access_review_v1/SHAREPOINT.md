# Publicação mensal no SharePoint

O Sentinel preserva os documentos locais e prepara uma fila. O conector SharePoint do desktop flow realiza o envio com sua própria conexão Microsoft. Nenhuma senha, token ou link de compartilhamento é armazenado na configuração do projeto.

## Configuração local

Copie `config/sharepoint.example.json` para `instance/access_review/config/sharepoint.json` ou execute o setup para criar o exemplo ausente. Preencha:

- `enabled`: `true` depois de configurar o conector no desktop flow.
- `site_url`: endereço HTTPS do site, obtido no SharePoint ou no seletor do conector. Não use link de compartilhamento nem o endereço `Forms/AllItems.aspx`.
- `folder_path`: caminho da biblioteca e pasta-base, separado por `/`, sem barra inicial. Exemplo: `Shared Documents/Revisoes de Acessos`. Use o caminho real da biblioteca; seu nome exibido pode ser diferente.

A pasta-base não inclui o ano. A publicação acrescenta `Ano/Mês/Sistema`. O ID completo da execução é acrescentado ao nome remoto para evitar sobrescrever outra revisão. Uma nova tentativa da mesma execução conserva os mesmos nomes e confirmações.

Restrinja a conexão Microsoft à biblioteca necessária, conforme as permissões disponíveis na organização. Restrinja também a edição das configurações, fila e documentos locais às contas responsáveis.

## Desktop flow

No fluxo que já executa `Executar-PAD.ps1`, adicione as ações abaixo **antes** de `Stop flow` dos códigos `0` e `2`. Execute somente quando `%Origem%` for `Mensal`. Preserve o código original da coleta em outra variável, pois os comandos de publicação produzem seus próprios códigos.

1. **Run PowerShell script**: na raiz do projeto, execute o comando abaixo com o mesmo Python do Sentinel e o mesmo `%ExecutionId%`. Capture a saída JSON. Código `2` indica falha na preparação; registre a pendência e encerre esse bloco sem repetir a coleta.

   ```powershell
   & $Python -B -m services.access_review_v1.sharepoint_publication prepare --execution-id $ExecutionId
   ```

   `$Python` e `$ExecutionId` representam os valores já configurados no fluxo. Não substitua pelo caminho de um pacote de testes. O comando não chama o SharePoint.

2. **Convert JSON to custom object**: converta a saída. Se `state` for `disabled`, não publique. Se for `confirmed`, o lote já foi conferido.
3. **For each** em `files`: processe apenas itens cujo `state` seja `pending`.
4. No conector **SharePoint**, use `destination.site_url` e a conexão Microsoft cadastrada. Garanta as pastas de `item.folder`, criando os níveis ausentes. Diferencie “não encontrado” de falha de autenticação ou permissão; não ignore todos os erros.
5. Consulte `item.folder/item.name`. Se o arquivo já existir, baixe seu conteúdo e confira-o antes de considerar o item concluído. Conteúdo divergente deve gerar pendência, sem sobrescrever. Se não existir, use **Convert file to binary data**, com `item.local_path`, seguido de **Create file**, com `item.folder`, `item.name` e os bytes convertidos. Evite execuções paralelas do mesmo bloco e, em corrida de criação, confira o arquivo existente.
6. Use **Get file content using path** para ler o arquivo remoto pelo caminho exato. Use **Convert binary data to file** e salve os bytes retornados no mesmo diretório de `item.local_path`, com o nome `item.id + '.verified'`. Nunca use o próprio snapshot local como confirmação.
7. Execute a confirmação, passando o ID do item e o caminho da cópia baixada:

   ```powershell
   & $Python -B -m services.access_review_v1.sharepoint_publication confirm --execution-id $ExecutionId --file-id $FileId --verified-file $DownloadedFile
   ```

   O comando compara SHA-256, registra a confirmação e remove somente a cópia `.verified`. O documento original e o snapshot de envio permanecem. A confirmação depende de o fluxo usar o conteúdo realmente recebido do SharePoint; o Python não autentica nem consulta o serviço diretamente.

8. No tratamento de falhas do bloco, execute:

   ```powershell
   & $Python -B -m services.access_review_v1.sharepoint_publication pending --execution-id $ExecutionId
   ```

   Registre a falha técnica no histórico protegido do fluxo, sem incluir conteúdo de documentos ou segredos. Não transforme a falha do envio em nova coleta. Preserve o tratamento original dos demais códigos de saída.

## Acompanhamento e reenvio

A fila fica em `runtime/sharepoint/<ExecutionId>/publication.json`, com snapshots, destino e confirmação por arquivo. Não edite esse registro manualmente. `prepare` devolve o mesmo lote, inclusive após reinício; o fluxo deve ignorar itens confirmados. Alterar o destino de uma fila existente exige tratamento administrativo, pois o reenvio para outro destino não é presumido.

Os eventos `SHAREPOINT_PENDING`, `SHAREPOINT_FILE_CONFIRMED`, `SHAREPOINT_CONFIRMED` e `SHAREPOINT_UPLOAD_PENDING` aparecem no log da revisão. O resultado da coleta e a situação da publicação são separados: a coleta pode ter terminado e a publicação continuar pendente. Interromper o PAD pode deixar a fila pendente sem emitir o último evento.

Para reenviar, execute somente o bloco de publicação com o ID original, sem passar outra vez pelo coletor. A fila não é reenviada automaticamente por um serviço independente. O fluxo precisa ser configurado e homologado com a conexão e a biblioteca reais antes de habilitar `enabled`.

Referência: [ações SharePoint no Power Automate Desktop](https://learn.microsoft.com/en-us/power-automate/desktop-flows/actions-reference/sharepoint).
