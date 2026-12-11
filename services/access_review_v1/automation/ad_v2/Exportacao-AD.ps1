Set-StrictMode -Version Latest

function Get-ExportField($Object,[string]$Name) {
    if($null -ne $Object -and $Object.PSObject.Properties[$Name]){return $Object.$Name}
    return $null
}
function Get-ReviewAuthorship([string]$Identity,[ValidateSet('Automatico','Manual','Mensal')][string]$Mode='Automatico',[string]$BotAccount=$env:SENTINEL_AD_BOT_ACCOUNT,[string]$Requester=$env:SENTINEL_ACCESS_REVIEW_REQUESTER,[string]$Trigger=$env:SENTINEL_ACCESS_REVIEW_TRIGGER) {
    $bot=([string]$BotAccount).Trim()
    if($bot -and $bot -notmatch '^[^\\/\s]+\\[^\\/\s]+$'){throw 'CONTA_BOT_CONFIGURADA_INVALIDA'}
    if($Trigger -and $Trigger -notin @('manual','monthly')){throw 'ORIGEM_EXECUCAO_INVALIDA'}
    if($Mode -eq 'Automatico'){
        $Mode=if($Trigger -eq 'manual'){'Manual'}elseif($Trigger -eq 'monthly'){'Mensal'}elseif($bot -and $Identity -ieq $bot){'Mensal'}else{'Manual'}
    }
    if($Mode -eq 'Mensal' -and -not $bot){throw 'CONTA_BOT_NAO_CONFIGURADA'}
    if($Mode -eq 'Mensal' -and $Identity -ine $bot){throw 'EXECUCAO_MENSAL_REQUER_CONTA_BOT_CONFIGURADA'}
    $Requester=([string]$Requester).Trim()
    if($Requester.Length -gt 160 -or $Requester -match '[\x00-\x1f\x7f]'){throw 'SOLICITANTE_INVALIDO'}
    if($Mode -eq 'Mensal' -and $Requester){throw 'AUTORIA_MENSAL_COM_SOLICITANTE'}
    if($Mode -eq 'Manual' -and $Trigger -eq 'manual' -and -not $Requester){throw 'SOLICITANTE_NAO_IDENTIFICADO'}
    if($Mode -eq 'Manual' -and $bot -and $Identity -ieq $bot -and (-not $Requester -or $Requester -ieq $bot)){throw 'SOLICITANTE_NAO_IDENTIFICADO'}
    $author=if($Mode -eq 'Mensal'){'Sentinel'}elseif($Requester){$Requester}else{$Identity}
    [pscustomobject]@{Modo=$Mode;Responsavel=$author;Solicitante=$(if($Mode -eq 'Manual'){$author}else{$null});IdentidadeReal=$Identity}
}
function Invoke-ReviewGeneration([string]$Coleta,[switch]$SomenteUsuarios) {
    $python=Get-Command python -CommandType Application -ErrorAction SilentlyContinue|Select-Object -First 1
    $pending=''
    if(-not $python){$pending='PYTHON_3_10_OU_SUPERIOR_NAO_LOCALIZADO'}
    else{
        & $python.Source -I -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'
        if($LASTEXITCODE -ne 0){$pending='PYTHON_3_10_OU_SUPERIOR_INDISPONIVEL'}
    }
    if($pending){
        $folder=Split-Path -Parent $Coleta
        $manifest=if($SomenteUsuarios){'Exportacao-Usuarios-Gerada.json'}else{'Documentos-Gerados.json'}
        [ordered]@{Classificacao='RESTRITA';Estado='MONTAGEM_PENDENTE';Coleta='Coleta-Piloto.json';Codigo=$pending}|ConvertTo-Json|Set-Content -LiteralPath (Join-Path $folder $manifest) -Encoding UTF8
        Add-Content -LiteralPath (Join-Path $folder 'Resumo.txt') -Value ('Montagem pendente: '+$pending) -Encoding UTF8
        Write-Warning 'Dados salvos. A montagem requer Python 3.10+. Pode copiar os resultados para uma maquina autorizada e executar Gerar-RevisaoAD.py sobre Coleta-Piloto.json.'
        Write-Host ('Coleta: '+$Coleta)
        return
    }
    $arguments=@('-I',(Join-Path $PSScriptRoot 'Gerar-RevisaoAD.py'),$Coleta)
    if($SomenteUsuarios){$arguments+='--somente-usuarios'}
    & $python.Source @arguments
    if($LASTEXITCODE -ne 0){throw 'MONTAGEM_COM_FALHA_DADOS_E_CAPTURAS_PRESERVADOS'}
}
function ConvertTo-ExportDate($Value) {
    if($null -eq $Value){return ''}
    if($Value -is [datetime]){return $Value.ToString('o')}
    return [string]$Value
}
function Get-DetailedReviewUsers($Context) {
    $Context.Users=@{}
    foreach($u in @(Get-ADUser -SearchBase $Context.DomainDN -Filter * -Server $Context.Server -ErrorAction Stop -Properties Enabled,DisplayName,EmailAddress,Title,Department,LastLogonDate,whenCreated,primaryGroupID,SamAccountName)){
        $Context.Users[$u.DistinguishedName]=$u
    }
    $export=Get-ReviewUsers $Context
    [pscustomobject]@{Exportacao=$export;Falhas=@($Context.Issues.ToArray())}
}
function Start-ReviewUsersExport($Context,[string]$Folder) {
    # Apenas dados da consulta; nunca credenciais ou caches compartilhados.
    $snapshot=@{DomainDN=$Context.DomainDN;DomainSID=$Context.DomainSID;Server=$Context.Server;Catalog=$Context.Catalog.Clone()}
    $inputPath=Join-Path $Folder ('consulta-xlsx-'+[guid]::NewGuid().ToString('N')+'.clixml')
    $outputPath=$inputPath+'.resultado'
    try{
        $snapshot|Export-Clixml -LiteralPath $inputPath -Depth 12 -Encoding UTF8
        $script=Join-Path $PSScriptRoot 'Consultar-UsuariosAD.ps1'
        $arguments=@('-NoLogo','-NoProfile','-File',('"'+$script+'"'),'-Entrada',('"'+$inputPath+'"'),'-Saida',('"'+$outputPath+'"'))
        $worker=Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -ArgumentList $arguments -WindowStyle Minimized -PassThru
        [pscustomobject]@{Worker=$worker;Entrada=$inputPath;Saida=$outputPath}
    }catch{Remove-Item -LiteralPath $inputPath -Force -ErrorAction SilentlyContinue;throw}
}
function Complete-ReviewUsersExport($Task) {
    try{
        $Task.Worker.WaitForExit()
        if($Task.Worker.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $Task.Saida -PathType Leaf)){throw 'EXPORTACAO_PARALELA_INCOMPLETA'}
        $result=Import-Clixml -LiteralPath $Task.Saida
        if(-not $result.Exportacao){throw 'EXPORTACAO_PARALELA_INCOMPLETA'}
        return $result
    }finally{
        $Task.Worker.Dispose()
        Remove-Item -LiteralPath $Task.Entrada,$Task.Saida,($Task.Saida+'.tmp') -Force -ErrorAction SilentlyContinue
    }
}
function Get-ReviewUsers($Context) {
    $excluded=@{};$groupName='GGS_Suporte_Instalacao_Dominio'
    # Indexa vínculos uma vez; não consulta o AD separadamente para cada usuário.
    $parents=@{};$bySid=@{}
    foreach($g in $Context.Catalog.Values){
        $sid=[string]$g.SID.Value;$bySid[$sid]=$g
        foreach($dn in @(Get-ExportField $g 'member')){
            if(-not $dn){continue}
            if(-not $parents.ContainsKey($dn)){$parents[$dn]=[Collections.Generic.List[object]]::new()}
            $parents[$dn].Add($g)
        }
    }
    $metadata=[ordered]@{Filtro='Todos os usuarios; sem filtro Enabled ou Domain Users';IncluiDesativados=$true;GrupoExcluido=$groupName;RegraExclusao='Excluir membros de Instalacao_Dominio somente quando nao pertencem a outro GGS_Suporte_*';InclusaoGrupoPrimario=$true;ExpandirGruposAninhados=$true;Estado='CONCLUIDO_NA_VISIBILIDADE_DA_CONTA';GrupoEncontrado=$false;UsuariosConsultados=$Context.Users.Count;UsuariosAtivos=0;UsuariosDesativados=0;UsuariosExcluidos=0;UsuariosMantidosPorOutroSuporte=0;UsuariosExportados=0}
    $groups=@($Context.Catalog.Values|Where-Object{
        (Get-ExportField $_ 'SamAccountName') -ieq $groupName -or $_.Name -ieq $groupName
    })
    if($groups.Count -gt 1){
        $metadata.Estado='INCOMPLETO_GRUPO_DE_EXCLUSAO_AMBIGUO'
        $Context.Issues.Add([pscustomobject]@{Etapa='EXPORTACAO_USUARIOS';Alvo=$groupName;Codigo='GRUPO_DE_EXCLUSAO_AMBIGUO'})
    }elseif($groups.Count -eq 1){
        $metadata.GrupoEncontrado=$true
        foreach($member in @(Get-ExpandedMembers $Context $groups[0])){
            if($member.Tipo -eq 'user'){$excluded[$member.DN]=$true}
        }
        if($Context.MembershipIncomplete){$metadata.Estado='INCOMPLETO_EXPANSAO_DO_GRUPO_DE_EXCLUSAO'}
    }else{$metadata.Estado='GRUPO_DE_EXCLUSAO_NAO_LOCALIZADO_NENHUMA_EXCLUSAO_POR_GRUPO'}
    $rows=[Collections.Generic.List[object]]::new()
    foreach($u in $Context.Users.Values){
        $enabled=Get-ExportField $u 'Enabled'
        if($null -eq $enabled){
            $metadata.Estado='INCOMPLETO_ESTADO_DE_USUARIO_NAO_INFORMADO'
            $Context.Issues.Add([pscustomobject]@{Etapa='EXPORTACAO_USUARIOS';Alvo=$u.DistinguishedName;Codigo='ENABLED_NAO_INFORMADO'})
            continue
        }
        if($enabled){$metadata.UsuariosAtivos++}else{$metadata.UsuariosDesativados++}
        $name=Get-ExportField $u 'DisplayName';if(-not $name){$name=$u.Name}
        $queue=[Collections.Generic.Queue[object]]::new();$seen=@{};$userGroups=[Collections.Generic.List[object]]::new()
        foreach($g in @($parents[$u.DistinguishedName])){if($g){$queue.Enqueue($g)}}
        $primary=Get-ExportField $u 'primaryGroupID'
        if($primary -and $bySid.ContainsKey($Context.DomainSID+'-'+$primary)){$queue.Enqueue($bySid[$Context.DomainSID+'-'+$primary])}
        while($queue.Count){
            $g=$queue.Dequeue();$dn=$g.DistinguishedName
            if($seen.ContainsKey($dn)){continue};$seen[$dn]=$true
            $userGroups.Add([pscustomobject]@{Nome=$g.Name;SID=[string]$g.SID.Value;Categoria=[string](Get-ExportField $g 'GroupCategory')})
            foreach($parent in @($parents[$dn])){if($parent){$queue.Enqueue($parent)}}
        }
        if($excluded.ContainsKey($u.DistinguishedName)){
            $otherSupport=@($userGroups|Where-Object{$_.Nome -like 'GGS_Suporte_*' -and $_.Nome -ine $groupName})
            if($otherSupport.Count -eq 0){$metadata.UsuariosExcluidos++;continue}
            $metadata.UsuariosMantidosPorOutroSuporte++
        }
        $rows.Add([pscustomobject]@{Login=[string](Get-ExportField $u 'SamAccountName');Nome=[string]$name;Email=[string](Get-ExportField $u 'EmailAddress');Cargo=[string](Get-ExportField $u 'Title');Departamento=[string](Get-ExportField $u 'Department');Ativo=[bool]$enabled;UltimoLogonAproximado=(ConvertTo-ExportDate (Get-ExportField $u 'LastLogonDate'));CriadoEm=(ConvertTo-ExportDate (Get-ExportField $u 'whenCreated'));DN=$u.DistinguishedName;Grupos=@($userGroups.ToArray()|Sort-Object Nome,SID)})
    }
    $metadata.UsuariosExportados=$rows.Count
    $metadata.Grupos='VINCULOS_DIRETOS_ANINHADOS_E_PRIMARIO_NO_CATALOGO_VISIVEL'
    [pscustomobject]@{Resumo=[pscustomobject]$metadata;Registros=@($rows.ToArray()|Sort-Object Departamento,Nome,Login,DN)}
}
function Get-ReviewServers($Context) {
    # Somente inventario do AD. Nao abre RDP/WinRM nem consulta SAM dos servidores.
    $rows=@(foreach($c in @(Get-ADComputer -SearchBase $Context.DomainDN -Filter * -Properties OperatingSystem,DNSHostName,Enabled,primaryGroupID,userAccountControl -Server $Context.Server -ErrorAction Stop)){
        $pg=Get-ExportField $c 'primaryGroupID';$uac=Get-ExportField $c 'userAccountControl'
        $os=[string](Get-ExportField $c 'OperatingSystem')
        $role='';$basis=''
        if($pg -eq 521){$role='RODC';$basis='primaryGroupID=521'}
        elseif($pg -eq 516 -or ($null -ne $uac -and ([long]$uac -band 8192))){$role='DC';$basis='primaryGroupID=516 ou SERVER_TRUST_ACCOUNT'}
        elseif($os -match '(?i)server'){$role='SERVIDOR_MEMBRO';$basis='OperatingSystem indica Server'}
        elseif($c.Name -notmatch '^[A-Za-z]{3}-[A-Za-z0-9]{6}$' -and [string]::IsNullOrWhiteSpace($os)){$role='CANDIDATO_NAO_CONFIRMADO';$basis='Fora do padrao de estacao; sistema operacional ausente'}
        if(-not $role){continue}
        [pscustomobject]@{Nome=$c.Name;DNS=[string](Get-ExportField $c 'DNSHostName');SistemaOperacional=$os;Papel=$role;Criterio=$basis;Ativo=(Get-ExportField $c 'Enabled');DN=$c.DistinguishedName;ColetaLocal='NAO_EXECUTADA_NESTE_PACOTE'}
    })
    return @($rows|Sort-Object Papel,Nome,DN)
}
