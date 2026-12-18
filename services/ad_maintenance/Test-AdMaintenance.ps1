#Requires -Version 5.1
<#
.SYNOPSIS
Coleta somente leitura para homologacao. Nao altera AD nem envia mensagens.
.EXAMPLE
.\Test-AdMaintenance.ps1
.EXAMPLE
.\Test-AdMaintenance.ps1 -OnlyReviewContainer
.EXAMPLE
.\Test-AdMaintenance.ps1 -OnlyUnifiedComputers
#>
[CmdletBinding()]
param(
    [string[]]$Server,
    [string]$OutputPath = (Join-Path (Get-Location) ('Resultado-AD-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))),
    [Alias('OnlyDefaultContainer')][switch]$OnlyReviewContainer,
    [switch]$OnlyUnifiedComputers,
    [switch]$OnlyUsers,
    [string]$ConfigPath,
    [string]$BaselineStatePath,
    [string[]]$InfraEmails
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if (@($OnlyReviewContainer,$OnlyUnifiedComputers,$OnlyUsers | Where-Object { $_ }).Count -gt 1) { throw 'Escolha somente um modo restrito.' }
$onlyComputers = $OnlyReviewContainer -or $OnlyUnifiedComputers
Import-Module (Join-Path $PSScriptRoot 'AdMaintenance.psm1') -Force
Import-Module ActiveDirectory -ErrorAction Stop
$config = if ($ConfigPath) { Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json }
    else { [pscustomobject]@{HostnamePattern='^[A-Z]{3}-[A-Z0-9]{6}$'; ExcludedOUs=@(); ExcludedGuids=@()} }
if (-not $Server) {
    $Server = @((Get-ADForest -ErrorAction Stop).Domains | ForEach-Object {
        [string](Get-ADDomainController -Discover -DomainName $_ -Writable -ErrorAction Stop).HostName
    })
}
if (@($Server).Count -eq 0) { throw 'Nenhum dominio encontrado.' }
if (Test-Path -LiteralPath $OutputPath) { throw 'Use um diretorio de saida novo para preservar resultados anteriores.' }
$output = [IO.Path]::GetFullPath($OutputPath)
$acl = New-Object Security.AccessControl.DirectorySecurity
$acl.SetAccessRuleProtection($true, $false)
foreach ($sid in @([Security.Principal.WindowsIdentity]::GetCurrent().User.Value,'S-1-5-18','S-1-5-32-544')) {
    $identity = New-Object Security.Principal.SecurityIdentifier($sid)
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($identity,'FullControl','ContainerInherit,ObjectInherit','None','Allow')))
}
$directory = New-Object IO.DirectoryInfo($output)
$directory.Create($acl)
$now = Get-Date
$users = New-Object 'Collections.Generic.List[object]'
$computers = New-Object 'Collections.Generic.List[object]'
$regionals = New-Object 'Collections.Generic.List[object]'
$groupDiagnostics = New-Object 'Collections.Generic.List[object]'
$errorsFound = New-Object 'Collections.Generic.List[object]'
$timings = New-Object 'Collections.Generic.List[object]'
$userIndex = @{}
$recipientCache = @{}
$decisions=@()
if ($BaselineStatePath -and -not $OnlyUsers) { $decisions=@(Read-RegionalDecisions $BaselineStatePath) }
$proposedActions = New-Object 'Collections.Generic.List[object]'
$domainComputerCount=0
if (-not $InfraEmails -and $config.PSObject.Properties['InfraEmails']) { $InfraEmails = @($config.InfraEmails) }

function Export-PrivateCsv($Rows, [string]$Name, [string[]]$Columns) {
    $path = Join-Path $output $Name
    if ($Rows.Count -eq 0) { ($Columns -join ';') | Set-Content -LiteralPath $path -Encoding UTF8; return }
    $Rows | ForEach-Object {
        $safe = $null
        foreach ($property in $_.PSObject.Properties) {
            $value = $property.Value
            if ($value -is [string] -and $value -match '^[=+\-@\t\r\n]') {
                if ($null -eq $safe) { $safe = $_.PSObject.Copy() }
                $safe.PSObject.Properties[$property.Name].Value = "'" + $value
            }
        }
        if ($null -eq $safe) { $_ } else { $safe }
    } | Export-Csv -LiteralPath $path -Delimiter ';' -NoTypeInformation -Encoding UTF8
}
function Get-LastLogonText($Timestamp) {
    if ($null -eq $Timestamp -or [long]$Timestamp -le 0) { return '' }
    try { return [datetime]::FromFileTimeUtc([long]$Timestamp).ToLocalTime().ToString('dd/MM/yyyy HH:mm') }
    catch { return '' }
}
function Register-Stage([string]$Dc, [string]$Stage, $Watch, [int]$Count) {
    $seconds = [math]::Round($Watch.Elapsed.TotalSeconds,3)
    $timings.Add([pscustomobject]@{Servidor=$Dc; Etapa=$Stage; Segundos=$seconds; Registros=$Count})
    Write-Host "$Stage : $Count registros em $seconds segundos."
}

foreach ($dc in ($Server | Sort-Object -Unique)) {
    Write-Host "Consultando AD: $dc (somente leitura)"
    $stage = 'Dominio'
    try {
        $root = Get-ADRootDSE -Server $dc -ErrorAction Stop
        $query = @{Server=$dc; SearchBase=$root.defaultNamingContext; SearchScope='Subtree'; Filter='*'; ErrorAction='Stop'}
        $stage = 'Usuarios'
        $watch = [Diagnostics.Stopwatch]::StartNew()
        $domainUsers = @()
        if (-not $onlyComputers) {
            $domainUsers = @(Get-ADUser @query -Properties lastLogonTimestamp,pager,mail,adminCount,ProtectedFromAccidentalDeletion,userAccountControl)
        }
        Register-Stage $dc 'ConsultaUsuariosAD' $watch $domainUsers.Count
        $watch.Restart()
        foreach ($user in $domainUsers) {
            if (Test-IgnoredContainer $user.DistinguishedName) { continue }
            $userIndex[$user.DistinguishedName] = [pscustomobject]@{Enabled=$user.Enabled; mail=[string]$user.mail}
            $days = Get-InactivityDays $user.lastLogonTimestamp $now
            $protected = Test-ProtectedObject $user $config
            $inactive = $user.Enabled -and $null -ne $days -and $days -ge 90
            if ($inactive -and -not $protected) {
                $last = Get-LastLogonText $user.lastLogonTimestamp
                $proposedActions.Add([pscustomobject]@{DataColeta=$now.ToString('o'); Servidor=$dc; Nome=$user.SamAccountName;
                    UltimoLogon=$last; DiasInativos=$days; GUID=[string]$user.ObjectGUID; Acao='DisableUser'; Executada=$false;
                    AnotacaoProposta="Usuario desativado devido a inatividade h$([char]0x00E1) $days dias. (Ultimo Logon $last)"})
            }
            $users.Add([pscustomobject]@{Servidor=$dc; Usuario=$user.SamAccountName; Habilitado=$user.Enabled;
                UltimoLogon=(Get-LastLogonText $user.lastLogonTimestamp); DiasInativos=$days;
                TimestampInconclusivo=($null -eq $days); Inativo90Dias=$inactive; Protegido=$protected;
                Desativaria=($inactive -and -not $protected); PagerInvalido=($user.Enabled -and -not (Test-PagerValid $user.pager));
                GUID=[string]$user.ObjectGUID; PastaAD=$user.DistinguishedName})
        }
        Register-Stage $dc 'AnaliseUsuarios' $watch $domainUsers.Count
        if ($OnlyUsers) { continue }
        $stage = 'ComputadoresPendentes'
        $watch.Restart()
        $structure=Get-RegionalStructure $dc $root.defaultNamingContext
        $reviewContainer = $structure.ReviewContainerDN
        $domainCount=0
        $baselineEvidence=$null
        if ($OnlyReviewContainer) {
            $hosts = @(Get-ComputersInReviewContainer $dc $reviewContainer)
            $domainCount=$hosts.Count
        } else {
            $hosts = @(Get-UnifiedComputers $dc $root.defaultNamingContext -IncludeAll:(-not $OnlyUnifiedComputers) -TotalCount ([ref]$domainCount) -BaselineEvidence ([ref]$baselineEvidence) -ReviewContainerDN $reviewContainer)
        }
        $domainComputerCount+=$domainCount
        $reviewHosts = @($hosts | Where-Object { (Get-DnParent $_.DistinguishedName).Equals($reviewContainer,[StringComparison]::OrdinalIgnoreCase) })
        $reviewIds = @{}
        foreach ($defaultHost in $reviewHosts) { $reviewIds[[string]$defaultHost.ObjectGUID]=$true }
        $queryStage = if ($OnlyReviewContainer) { 'ConsultaComputadoresPendentes' } else { 'ConsultaUnificadaComputadoresAD' }
        Register-Stage $dc $queryStage $watch $domainCount
        $stage = 'Regionais'
        $watch.Restart()
        $groups = @()
        if (-not $OnlyReviewContainer) {
            $discoveredGroups=$null
            $groups = @(Get-RegionalGroups $dc $root.defaultNamingContext $baselineEvidence.ToArray() -Structure $structure -GroupDiagnostics ([ref]$discoveredGroups))
            foreach ($foundGroup in $discoveredGroups) { $groupDiagnostics.Add($foundGroup) }
            $domainDecisions=@($decisions | Where-Object Server -ieq $dc)
            $groups=@(Resolve-SharedRegionalSupport $groups -UserIndex $userIndex -Catalog $discoveredGroups.ToArray())
            $groups=@(Merge-RegionalDecisions $groups $discoveredGroups.ToArray() $domainDecisions)
        }
        $groupsByPrefix = @{}
        foreach ($group in $groups) {
            if ($group.Prefix) {
                if (-not $groupsByPrefix.ContainsKey($group.Prefix)) { $groupsByPrefix[$group.Prefix] = New-Object 'Collections.Generic.List[object]' }
                $groupsByPrefix[$group.Prefix].Add($group)
            }
            $regionals.Add($group)
        }
        Register-Stage $dc 'DescobertaRegionaisAD' $watch $groups.Count
        $stage = 'Computadores'
        $watch.Restart()
        $watch.Restart()
        $emailWatch = New-Object Diagnostics.Stopwatch
        $emailGroups = 0
        $index = 0
        foreach ($computer in $hosts) {
            $index++
            if ($index -eq 1 -or $index % 100 -eq 0 -or $index -eq $hosts.Count) {
                Write-Progress -Activity "Diagnostico AD - $dc" -Status "$index/$($hosts.Count): $($computer.Name)" -PercentComplete (100*$index/[math]::Max(1,$hosts.Count))
            }
            $days = Get-InactivityDays $computer.lastLogonTimestamp $now
            $protected = Test-ProtectedObject $computer $config
            $disposition = Get-UnifiedComputerDisposition $computer $config $reviewContainer $now
            $creationHours = Get-ComputerAgeHours $computer $now
            $createdText = ''
            if ($null -ne $creationHours) { $createdText=$computer.whenCreated.ToUniversalTime().ToString('o') }
            $decision = $null
            if (-not $onlyComputers) { $decision = Get-ComputerDecision $computer $config $now }
            if (-not $OnlyReviewContainer -and -not $decision -and $disposition -eq 'DeleteMicrosoftHostname') { $decision='DeleteMicrosoftHostname' }
            if ($decision -and -not $protected) {
                $proposedActions.Add([pscustomobject]@{DataColeta=$now.ToString('o'); Servidor=$dc; Nome=$computer.Name;
                    UltimoLogon=(Get-LastLogonText $computer.lastLogonTimestamp); DiasInativos=$days;
                    GUID=[string]$computer.ObjectGUID; Acao=$decision; Executada=$false; AnotacaoProposta=''})
            }
            $prefix = if ($computer.Name.Length -ge 3) { $computer.Name.Substring(0,3).ToUpperInvariant() } else { '' }
            $matchesRegional = @()
            if ($disposition -eq 'RegionalPending' -and $groupsByPrefix.ContainsKey($prefix)) {
                $matchesRegional = @(Get-RegionalMapping $computer $groupsByPrefix[$prefix] $dc $reviewContainer)
            }
            $recipients = @()
            $groupName = ''
            $link = if ($disposition -ne 'RegionalPending') { 'Nao se aplica' } elseif ($matchesRegional.Count -eq 1) { 'Unico' } elseif ($matchesRegional.Count -gt 1) { 'Ambiguo' } else { 'Nao localizado' }
            if ($matchesRegional.Count -eq 1) {
                $groupName = $matchesRegional[0].GroupName
                $cacheGuids=@($matchesRegional[0].GroupGuid)
                if ($matchesRegional[0].PSObject.Properties['SupportGroupGuids']) { $cacheGuids=@($matchesRegional[0].SupportGroupGuids) }
                $key = $dc+'/'+(@($cacheGuids | Sort-Object) -join ',')
                if (-not $recipientCache.ContainsKey($key)) {
                    $emailGroups++
                    $emailWatch.Start()
                    try { $recipientCache[$key] = @(Get-RegionalRecipients $computer $groups $dc -UserIndex $userIndex -ReviewContainerDN $reviewContainer) }
                    catch { $recipientCache[$key] = @(); $errorsFound.Add([pscustomobject]@{Servidor=$dc; Etapa='EmailsGrupo'; Tipo=$_.Exception.GetType().Name}) }
                    finally { $emailWatch.Stop() }
                }
                $recipients = @($recipientCache[$key])
            }
            $inReview = $reviewIds.ContainsKey([string]$computer.ObjectGUID) -and
                (Get-DnParent $computer.DistinguishedName).Equals($reviewContainer,[StringComparison]::OrdinalIgnoreCase)
            $computers.Add([pscustomobject]@{Servidor=$dc; Computador=$computer.Name; DNS=$computer.DNSHostName; Sigla=$prefix;
                UltimoLogon=(Get-LastLogonText $computer.lastLogonTimestamp); DiasInativos=$days; TimestampInconclusivo=($null -eq $days);
                Protegido=$protected; Inativo90Dias=($null -ne $days -and $days -ge 90); HostnamePadraoWindows=(Test-MicrosoftHostname $computer.Name);
                CriadoEmUTC=$createdText; HorasDesdeCriacao=$creationHours; TratativaUnificada=$disposition;
                MotivoPotencial=$decision; Excluiria=([bool]$decision -and -not $protected);
                NomeForaPadrao=($computer.Name -cnotmatch $config.HostnamePattern); NaPastaPendente=[bool]$inReview;
                VinculoRegional=$link; GrupoSuporte=$groupName; EmailsSuporte=($recipients -join ','); GUID=[string]$computer.ObjectGUID; PastaAD=$computer.DistinguishedName})
        }
        Register-Stage $dc 'AnaliseComputadores' $watch $hosts.Count
        Register-Stage $dc 'EmailsGrupos_SubetapaDaAnalise' $emailWatch $emailGroups
    } catch {
        $errorsFound.Add([pscustomobject]@{Servidor=$dc; Etapa=$stage; Tipo=$_.Exception.GetType().Name})
        Write-Verbose ("{0}: {1}" -f $_.FullyQualifiedErrorId,$_.ScriptStackTrace)
        Write-Warning "Falha na etapa $stage em $dc. O resultado sera marcado como parcial."
    }
}
Write-Progress -Activity 'Diagnostico AD' -Completed
$reportWatch = [Diagnostics.Stopwatch]::StartNew()
$userColumns=@('Servidor','Usuario','Habilitado','UltimoLogon','DiasInativos','TimestampInconclusivo','Inativo90Dias','Protegido','Desativaria','PagerInvalido','GUID','PastaAD')
Export-PrivateCsv $users 'usuarios.csv' $userColumns
Export-PrivateCsv @($users | Where-Object PagerInvalido) 'pagers-invalidos.csv' $userColumns
$computerColumns=@('Servidor','Computador','DNS','Sigla','UltimoLogon','DiasInativos','TimestampInconclusivo','Protegido','Inativo90Dias','HostnamePadraoWindows','CriadoEmUTC','HorasDesdeCriacao','TratativaUnificada','MotivoPotencial','Excluiria','NomeForaPadrao','NaPastaPendente','VinculoRegional','GrupoSuporte','EmailsSuporte','GUID','PastaAD')
Export-PrivateCsv $computers 'computadores.csv' $computerColumns
$pending = @($computers | Where-Object NaPastaPendente)
Export-PrivateCsv $pending 'computadores-pendentes.csv' $computerColumns
$unified = @($computers | Where-Object TratativaUnificada -ne 'OutOfScope')
Export-PrivateCsv $unified 'computadores-operacao-unificada.csv' $computerColumns
$unknownNames=@($unified | Where-Object TratativaUnificada -eq 'UnknownHostname')
Export-PrivateCsv $unknownNames 'computadores-nomes-desconhecidos.csv' $computerColumns
Export-PrivateCsv $regionals 'regionais.csv' @('Server','Prefix','RegionalDN','ComputerFolderDN','GroupGuid','GroupName','GroupCount','GroupStatus','PrefixStatus','EvidenceCount','Status')
Export-PrivateCsv $groupDiagnostics 'grupos-suporte-descobertos.csv' @('Server','Name','SamAccountName','GroupGuid','GroupSid','DistinguishedName','ParentDN','RegionalDN','AccessSource','AllowRules','DenyRules','InheritedRules','Rights','Status')
$resolutionRequests=@(Get-RegionalResolutionRequests $regionals.ToArray() $groupDiagnostics.ToArray() $decisions)
if (-not $OnlyUsers -and -not $OnlyReviewContainer -and $errorsFound.Count -eq 0) {
    Write-RegionalBaseline (Join-Path $output 'baseline-regionais.json') $regionals.ToArray() -Requests $resolutionRequests -Catalog $groupDiagnostics.ToArray()
}
Export-PrivateCsv $errorsFound 'falhas.csv' @('Servidor','Etapa','Tipo')
Export-PrivateCsv $proposedActions 'acoes-propostas.csv' @('DataColeta','Servidor','Nome','UltimoLogon','DiasInativos','GUID','Acao','Executada','AnotacaoProposta')
Register-Stage '' 'ExportacaoInventario' $reportWatch ($users.Count+$computers.Count)
Export-PrivateCsv $timings 'tempos.csv' @('Servidor','Etapa','Segundos','Registros')
Write-Host "Inventario AD salvo em $output. Usuarios: $($users.Count); computadores: $($computers.Count)."
$reportWatch.Restart()
$notifications = New-Object 'Collections.Generic.List[object]'
$infra = @($InfraEmails | Where-Object { $_ })
$admins=@()
if ($config.PSObject.Properties['BaselineAdminEmails']) { $admins=@($config.BaselineAdminEmails) }
foreach ($request in $resolutionRequests) { $notifications.Add((Get-RegionalResolutionNotice $request $admins $output $true)) }
$badPager = @($users | Where-Object PagerInvalido | ForEach-Object Usuario)
if ($badPager.Count -gt 0) {
    $notifications.Add([pscustomobject]@{Tipo='Pager'; Para=$infra; Cc=@(); Itens=$badPager; Enviado=$false;
        Mensagem='Usuarios habilitados com Pager vazio ou contendo somente espacos. O atributo nao e alterado.'})
}
foreach ($batch in @($unified | Where-Object TratativaUnificada -eq 'RegionalPending' |
    Group-Object Servidor,Sigla,GrupoSuporte,EmailsSuporte)) {
    $first = $batch.Group[0]
    $support = @($first.EmailsSuporte.Split(',') | Where-Object { $_ })
    $to = $infra; $cc = @()
    if ($first.VinculoRegional -eq 'Unico' -and $support.Count -gt 0) { $to=$support; $cc=$infra }
    $notifications.Add([pscustomobject]@{Tipo='ComputadoresPendentes'; Para=$to; Cc=$cc; Itens=@($batch.Group | ForEach-Object Computador);
        Enviado=$false; Mensagem='Computadores pendentes na pasta Regionais/Computadores. Revisar e mover para a pasta Computadores da regional correta. Essa localizacao nao comprova ausencia de GPO aplicada.'})
}
$invalidNames = @($unknownNames | ForEach-Object Computador)
if ($invalidNames.Count -gt 0) {
    $notifications.Add([pscustomobject]@{Tipo='HostnameDesconhecido'; Para=$infra; Cc=@(); Itens=$invalidNames; Enviado=$false;
        Mensagem='Hostname desconhecido na consulta unificada. Revisao solicitada somente a Infra.'})
}
foreach ($kind in @('CreationUnknown','ProtectedMicrosoftHostname')) {
    $items = @()
    if ($kind -eq 'CreationUnknown') { $items=@($unified | Where-Object TratativaUnificada -eq 'CreationUnknown' | ForEach-Object Computador) }
    else { $items=@($unified | Where-Object { $_.TratativaUnificada -eq 'DeleteMicrosoftHostname' -and $_.Protegido } | ForEach-Object Computador) }
    if ($items.Count) { $notifications.Add([pscustomobject]@{Tipo=$kind; Para=$infra; Cc=@(); Itens=$items; Enviado=$false; Mensagem='Exclusao bloqueada por data de criacao inconclusiva ou protecao do objeto; revisar com Infra.'}) }
}
$previousMonth = $now.Date.AddDays(1-$now.Day).AddMonths(-1)
$inactivityProposals=@($proposedActions | Where-Object Acao -in @('DisableUser','DeleteInactiveComputer'))
$monthlyPreview = [ordered]@{Simulacao=$true; Enviado=$false; DiaEnvio=1; Para=$infra;
    MesAnteriorReferencia=$previousMonth.ToString('yyyy-MM'); Origem='Candidatos desta coleta, nao historico de acoes executadas';
    Mensagem='Previa de formato mensal. Nenhuma acao foi executada; estes candidatos nao compoem historico real.';
    TotalProposto=$inactivityProposals.Count; Acoes=$inactivityProposals}
$schedulePreview = @(
    @{Rotina='InatividadeUsuariosComputadoresEPager'; Frequencia='Diaria'; Horario='Configuravel'; Criada=$false},
    @{Rotina='ComputersPadraoENomesMicrosoft'; Frequencia='Diaria'; Horario='12:30'; Criada=$false},
    @{Rotina='RelatorioMensal'; Frequencia='Dia 01'; Horario='Configuravel'; Criada=$false}
)
ConvertTo-Json -InputObject @($notifications.ToArray()) -Depth 8 | Set-Content -LiteralPath (Join-Path $output 'previa-alertas.json') -Encoding UTF8
$monthlyPreview | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path $output 'previa-mensal.json') -Encoding UTF8
ConvertTo-Json -InputObject $schedulePreview -Depth 5 | Set-Content -LiteralPath (Join-Path $output 'previa-agendamentos.json') -Encoding UTF8
$overview = @(
    'TESTE COMPLETO DO PROJETO AD - SOMENTE LEITURA',
    '1. Inatividade: usuarios/computadores, >=90 dias; ver acoes-propostas.csv.',
    '2. Pager: somente usuarios habilitados com Pager vazio ou contendo apenas espacos; atributo preservado.',
    '3. Computadores pendentes em Regionais/Computadores: computadores-pendentes.csv.',
    'A verificacao e de localizacao no AD, nao de GPO aplicada. Nao ha consultas remotas.',
    '4. Hostname Microsoft: DESKTOP- seguido de sete alfanumericos; exclusao apenas com whenCreated de mais de seis horas.',
    'Operacao unificada: computadores-operacao-unificada.csv; desconhecidos: computadores-nomes-desconhecidos.csv.',
    'Alertas, destinatarios e copia Infra: previa-alertas.json (nao enviados).',
    'Relatorio mensal projetado: previa-mensal.json (nao e historico real).',
    'Agendamentos propostos: previa-agendamentos.json (nao criados).',
    'Envio/autenticacao Graph, mutacoes LDAP e agendador reais nao sao exercitados neste teste somente leitura.'
    'Duracao por etapa: tempos.csv. EmailsGrupos e uma subetapa de AnaliseComputadores, nao um tempo adicional.'
)
if ($infra.Count -eq 0) { $overview += 'Destinatarios Infra nao informados; Para/Cc Infra permanecem vazios nas previas.' }
if ($OnlyReviewContainer) { $overview += 'Escopo restrito a Computers: usuarios, Pager e propostas de desativacao/exclusao nao foram avaliados.' }
if ($OnlyUnifiedComputers) { $overview += 'Escopo unificado: Regionais/Computadores mais nomes DESKTOP-* no dominio. Usuarios, Pager e politica de 90 dias nao foram avaliados.' }
if ($OnlyUsers) { $overview=@('CONSULTA DE USUARIOS - SOMENTE LEITURA',
    'Somente usuarios do AD: inatividade e Pager vazio ou contendo somente espacos.',
    'O Pager nao e alterado. Qualquer valor nao vazio e aceito.',
    'usuarios.csv: inventario. pagers-invalidos.csv: somente usuarios habilitados com Pager invalido.',
    'acoes-propostas.csv: somente propostas de desativacao por inatividade. Nenhuma acao executada.',
    'Computadores, grupos e baseline nao foram consultados. Relatorios de computadores ficam vazios.',
    'Nenhuma mensagem ou tarefa foi criada. Datas e tempos: resumo.json e tempos.csv.') }
$overview | Set-Content -LiteralPath (Join-Path $output 'LEIA-RESULTADOS.txt') -Encoding UTF8
$maxChanges = if ($config.PSObject.Properties['MaxChanges']) { [int]$config.MaxChanges } else { 25 }
$maxPercent = if ($config.PSObject.Properties['MaxChangePercent']) { [double]$config.MaxChangePercent } else { 5 }
$disableCount = @($users | Where-Object Desativaria).Count
$deleteCount = @($computers | Where-Object Excluiria).Count
$usersPercent = if ($users.Count) { 100.0*$disableCount/$users.Count } else { 0 }
$computersPercent = if ($domainComputerCount) { 100.0*$deleteCount/$domainComputerCount } else { 0 }
$summary = [ordered]@{Inicio=$now.ToString('o'); Fim=(Get-Date).ToString('o'); Maquina=$env:COMPUTERNAME;
    SomenteLeitura=$true; ColetaADCompleta=($errorsFound.Count -eq 0); Servidores=@($Server);
    Escopo=$(if ($OnlyUsers) { 'SomenteUsuarios' } elseif ($OnlyReviewContainer) { 'SomenteComputadoresPendentes' } elseif ($OnlyUnifiedComputers) { 'ComputadoresUnificados' } else { 'ProjetoCompleto' });
    InatividadeEPagerAvaliados=(-not $onlyComputers); HostnameMicrosoftAvaliado=(-not $OnlyReviewContainer -and -not $OnlyUsers);
    Usuarios=$users.Count; DesativariaUsuarios=@($users | Where-Object Desativaria).Count;
    PagerInvalido=@($users | Where-Object PagerInvalido).Count; Computadores=$computers.Count;
    ExcluiriaComputadores=@($computers | Where-Object Excluiria).Count;
    ExcluiriaPorInatividade=@($computers | Where-Object { $_.Excluiria -and $_.MotivoPotencial -eq 'DeleteInactiveComputer' }).Count;
    ExcluiriaPorHostname=@($computers | Where-Object { $_.Excluiria -and $_.MotivoPotencial -eq 'DeleteMicrosoftHostname' }).Count;
    CandidatosComAmbosMotivos=@($computers | Where-Object { $_.Excluiria -and $_.Inativo90Dias -and $_.HostnamePadraoWindows }).Count;
    LimiteAbsoluto=$maxChanges; LimitePercentual=$maxPercent;
    LoteUsuariosBloqueado=($disableCount -gt $maxChanges -or $usersPercent -gt $maxPercent);
    LoteComputadoresBloqueado=($deleteCount -gt $maxChanges -or $computersPercent -gt $maxPercent);
    ComputadoresNaPastaPendente=$pending.Count;
    ComputadoresLidosNoDominio=$domainComputerCount; ComputadoresSelecionadosUnificacao=$unified.Count;
    AssociacoesRegionaisEncontradas=@($regionals | Where-Object Status -eq 'Ready').Count;
    PendenciasDecisaoRegional=$resolutionRequests.Count;
    AdminsBaselineConfigurados=(@($admins | Where-Object { $_ }).Count -gt 0);
    DecisoesRegionaisAplicadas=@($regionals | Where-Object PrefixStatus -eq 'Administrator' | Where-Object Status -eq 'Ready').Count;
    EncaminhamentosComSuporteCompartilhado=@($regionals | Where-Object PrefixStatus -eq 'SharedSupport' | Where-Object Status -eq 'Ready').Count;
    GruposSuporteEncontrados=@($groupDiagnostics | Select-Object -ExpandProperty GroupGuid -Unique).Count;
    GruposSemRegionalAssociada=@($groupDiagnostics | Where-Object Status -eq 'SemRegionalAssociada' | Select-Object -ExpandProperty GroupGuid -Unique).Count;
    VinculosGrupoRegionalPorSecurity=@($groupDiagnostics | Where-Object Status -eq 'RegionalIdentificada').Count;
    GruposCorporativosIgnorados=@($groupDiagnostics | Where-Object Status -eq 'IgnoradoInfra' | Select-Object -ExpandProperty GroupGuid -Unique).Count;
    RegistrosComSiglaAmbigua=@($regionals | Where-Object PrefixStatus -eq 'Ambiguous').Count;
    RegistrosSemGrupo=@($regionals | Where-Object GroupStatus -eq 'MissingGroup').Count;
    BaselineRegionalAtualizada=(-not $OnlyUsers -and -not $OnlyReviewContainer -and $errorsFound.Count -eq 0);
    MicrosoftAguardando6Horas=@($unified | Where-Object TratativaUnificada -eq 'GracePeriod').Count;
    CriacaoInconclusiva=@($unified | Where-Object TratativaUnificada -eq 'CreationUnknown').Count;
    NomesDesconhecidos=$unknownNames.Count;
    ConsultaPastaPendenteCompleta=(-not $OnlyUsers -and $errorsFound.Count -eq 0); Falhas=$errorsFound.Count;
    AlertasPropostos=$notifications.Count; AcoesPropostas=$proposedActions.Count; InfraConfigurada=($infra.Count -gt 0);
    EnviosReais='Nao executados'; AgendamentosReais='Nao criados';
    Observacao='Diagnostico somente leitura. lastLogonTimestamp pode estar defasado. Nenhuma alteracao ou mensagem executada.'}
$summary | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $output 'resumo.json') -Encoding UTF8
Register-Stage '' 'GeracaoPreviasEResumo' $reportWatch $notifications.Count
Export-PrivateCsv $timings 'tempos.csv' @('Servidor','Etapa','Segundos','Registros')
[pscustomobject]$summary | Format-List | Out-String | Tee-Object -FilePath (Join-Path $output 'resumo.txt') | Write-Host
Write-Host "Relatorios privados em: $output"
if ($errorsFound.Count -gt 0) { Write-Warning 'Resultado parcial: confira falhas.csv.' }
