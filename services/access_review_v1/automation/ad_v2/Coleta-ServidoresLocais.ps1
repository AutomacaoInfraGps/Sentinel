Set-StrictMode -Version Latest

function Get-LocalReviewGpo($Context) {
    # A GPO informa cobertura; nunca autoriza ou bloqueia a tentativa WinRM.
    $id=if($env:SENTINEL_AD_LOCAL_GPO_ID){$env:SENTINEL_AD_LOCAL_GPO_ID}else{'1a3c76dc-a1db-47ca-baba-b7f931561b95'}
    Import-Module GroupPolicy -ErrorAction Stop
    $gpo=Get-GPO -Guid ([guid]$id) -Domain $Context.DomainName -Server $Context.Server -ErrorAction Stop
    [xml]$xml=Get-GPOReport -Guid $gpo.Id -Domain $Context.DomainName -Server $Context.Server -ReportType Xml -ErrorAction Stop
    $links=@($xml.SelectNodes("//*[local-name()='LinksTo']"))
    $permissions=@(Get-GPPermission -Guid $gpo.Id -Domain $Context.DomainName -Server $Context.Server -All -ErrorAction Stop)
    $broad=@($permissions|Where-Object{$_.Permission -eq 'GpoApply' -and $_.Trustee.Sid.Value -eq 'S-1-5-11'}).Count -gt 0
    $site=@($links|Where-Object{$_.Enabled -eq 'true' -and -not ([string]$_.SOMPath).StartsWith($Context.DomainName+'/',[StringComparison]::OrdinalIgnoreCase) -and $_.SOMPath -ine $Context.DomainName}).Count -gt 0
    [pscustomobject]@{Id=$gpo.Id;Nome=$gpo.DisplayName;Estado=[string]$gpo.GpoStatus;FiltroAdicional=([bool]$gpo.WmiFilter -or -not $broad -or $site)}
}

function Get-LocalReviewCoverage($Context,$Gpo,[string]$DN,$Cache) {
    if($null -eq $Gpo){return 'INDETERMINADO'}
    if($Gpo.Estado -in @('AllSettingsDisabled','ComputerSettingsDisabled')){return 'COMPUTADOR_DESABILITADO_NA_GPO'}
    if($Gpo.FiltroAdicional){return 'INDETERMINADO_FILTROS_ADICIONAIS'}
    $parent=Get-RegionalParentDN $DN
    # Objetos sob CN=Computers recebem os vinculos do dominio, nao de uma OU ficticia.
    if(-not $parent.StartsWith('OU=',[StringComparison]::OrdinalIgnoreCase)){$parent=$Context.DomainDN}
    if(-not $Cache.ContainsKey($parent)){
        $inheritance=Get-GPInheritance -Target $parent -Domain $Context.DomainName -Server $Context.Server -ErrorAction Stop
        $Cache[$parent]=@($inheritance.InheritedGpoLinks|Where-Object{$_.Enabled -and $_.GpoId -eq $Gpo.Id}).Count -gt 0
    }
    if($Cache[$parent]){return 'VINCULO_NO_ESCOPO_NAO_COMPROVA_APLICACAO'}
    return 'FORA_DOS_VINCULOS_DA_GPO'
}

function Get-LocalServerData {
            param([string]$CollectorName=$env:COMPUTERNAME)
            $ErrorActionPreference='Stop'
            $ips=@()
            try{
                $destinations=@(Resolve-DnsName -Name $CollectorName -Type A -DnsOnly -ErrorAction Stop|Where-Object{$_.PSObject.Properties['IPAddress']}|ForEach-Object IPAddress|Sort-Object -Unique)
                if(-not $destinations.Count){throw 'COLETOR_SEM_IPV4'}
                $sources=@(foreach($destination in $destinations){
                    # UDP Connect seleciona a origem sem Send/Receive e sem consultar CIM.
                    $socket=New-Object -TypeName System.Net.Sockets.UdpClient -ArgumentList ([Net.Sockets.AddressFamily]::InterNetwork)
                    try{
                        $socket.Connect([Net.IPAddress]::Parse($destination),9)
                        $address=$socket.Client.LocalEndPoint.Address
                        if($null -eq $address){throw 'ROTA_DE_ORIGEM_NAO_CONFIRMADA'}
                    }finally{$socket.Dispose()}
                    if($address.AddressFamily -ne 'InterNetwork' -or [Net.IPAddress]::IsLoopback($address) -or
                        $address.ToString() -match '^(0\.|169\.254\.)' -or $address.GetAddressBytes()[0] -ge 224){throw 'IP_DE_ORIGEM_NAO_ELEGIVEL'}
                    $address.ToString()
                })
                $sources=@($sources|Sort-Object -Unique)
                if($sources.Count -eq 1){$ips=@($sources[0])}
            }catch{} # Sem origem unica confirmada, o chamador registra aviso em vez de adivinhar.
            $users=@();$admins=@();$failures=@();$notices=@()
            try{
                $users=@(Get-LocalUser -ErrorAction Stop|Sort-Object Name|ForEach-Object{
                    [pscustomobject]@{Conta=$_.Name;NomeCompleto=$_.FullName;Estado=$(if($_.Enabled){'Habilitada'}else{'Desabilitada'});Descricao=$_.Description;SID=$_.SID.Value;
                        UltimoLogon=$(if($_.LastLogon){$_.LastLogon.ToString('dd/MM/yyyy HH:mm:ss')}else{'Não informado'});SenhaAlteradaEm=$(if($_.PasswordLastSet){$_.PasswordLastSet.ToString('dd/MM/yyyy HH:mm:ss')}else{'Não informado'})}
                })
            }catch{$failures+='USUARIOS_LOCAIS_NAO_CONSULTADOS'}
            try{
                $group=Get-LocalGroup -SID 'S-1-5-32-544' -ErrorAction Stop
                try{
                    $admins=@(Get-LocalGroupMember -Group $group -ErrorAction Stop|Sort-Object Name|ForEach-Object{
                        [pscustomobject]@{Conta=$_.Name;Tipo=[string]$_.ObjectClass;Origem=[string]$_.PrincipalSource;SID=$_.SID.Value}
                    })
                }catch{
                    # O cmdlet pode falhar para todo o grupo por um unico SID sem nome.
                    $admins=@()
                    $entry=New-Object -TypeName System.DirectoryServices.DirectoryEntry -ArgumentList ('WinNT://{0}/{1},group' -f $env:COMPUTERNAME,$group.Name)
                    try{
                        foreach($member in @($entry.psbase.Invoke('Members'))){
                            try{
                                $sidBytes=$member.GetType().InvokeMember('objectSID',[Reflection.BindingFlags]::GetProperty,$null,$member,$null)
                                $sid=[Security.Principal.SecurityIdentifier]::new([byte[]]$sidBytes,0).Value
                            }catch{
                                if('ADMINISTRADORES_LOCAIS_NAO_CONSULTADOS' -notin $failures){$failures+='ADMINISTRADORES_LOCAIS_NAO_CONSULTADOS'}
                                continue
                            }
                            $name='';$path='';$kind='Não identificado'
                            try{$name=[string]$member.GetType().InvokeMember('Name',[Reflection.BindingFlags]::GetProperty,$null,$member,$null)}catch{}
                            try{$path=[string]$member.GetType().InvokeMember('AdsPath',[Reflection.BindingFlags]::GetProperty,$null,$member,$null)}catch{}
                            try{$kind=[string]$member.GetType().InvokeMember('Class',[Reflection.BindingFlags]::GetProperty,$null,$member,$null)}catch{}
                            $parts=@(($path -replace '^WinNT://','') -split '/'|Where-Object{$_})
                            $unresolved=-not $name -or $name -match '^S-1-\d+(?:-\d+)+$' -or $parts.Count -lt 2
                            if($unresolved){
                                $account='Membro não identificado';$kind='Não identificado';$origin='Não identificada'
                                $notices+=[pscustomobject]@{Codigo='ADMINISTRADOR_NAO_IDENTIFICADO';SID=$sid}
                            }else{
                                $account=$parts[-2]+'\'+$name
                                $origin=if($parts[-2] -ieq $env:COMPUTERNAME){'Local'}else{'ActiveDirectory'}
                                if($kind -ieq 'user'){$kind='User'}elseif($kind -ieq 'group'){$kind='Group'}
                            }
                            $admins+=[pscustomobject]@{Conta=$account;Tipo=$kind;Origem=$origin;SID=$sid}
                        }
                    }finally{if($null -ne $entry){$entry.Dispose()}}
                    $admins=@($admins|Sort-Object Conta,SID)
                }
            }catch{$failures+='ADMINISTRADORES_LOCAIS_NAO_CONSULTADOS'}
            [pscustomobject]@{Servidor=$env:COMPUTERNAME;IPs=$ips;ConsultadoEm=(Get-Date).ToString('o');Usuarios=$users;Administradores=$admins;Falhas=$failures;Avisos=$notices}
}

function Invoke-LocalServerQuery([string]$Computer,[int]$TimeoutSeconds=60) {
    $job=$null
    try{
        $options=New-PSSessionOption -OpenTimeout 10000 -OperationTimeout 15000
        $read=${function:Get-LocalServerData}
        $collector=$env:COMPUTERNAME
        if($Computer.Contains('.')){$collector+='.'+$Computer.Split('.',2)[1]}
        # No proprio coletor, consulta localmente em job, preservando o mesmo timeout.
        if($Computer.Split('.')[0] -ieq $env:COMPUTERNAME){$job=Start-Job -ScriptBlock $read -ArgumentList $collector -ErrorAction Stop}
        else{$job=Invoke-Command -ComputerName $Computer -Authentication Kerberos -SessionOption $options -AsJob -ArgumentList $collector -ErrorAction Stop -ScriptBlock $read}
        if(-not (Wait-Job -Job $job -Timeout $TimeoutSeconds)){throw [TimeoutException]::new('WINRM_TIMEOUT')}
        $reply=@(Receive-Job -Job $job -ErrorAction Stop)
        if($reply.Count -ne 1 -or -not $reply[0].Servidor){throw 'RESPOSTA_WINRM_INVALIDA'}
        foreach($field in @('IPs','ConsultadoEm','Usuarios','Administradores','Falhas')){
            if(-not $reply[0].PSObject.Properties[$field]){throw 'RESPOSTA_WINRM_INVALIDA'}
        }
        return $reply[0]
    }finally{
        if($null -ne $job){Stop-Job -Job $job -ErrorAction SilentlyContinue;Remove-Job -Job $job -Force -ErrorAction SilentlyContinue}
    }
}

function Compare-LocalServerInventory([object[]]$Servers,[string[]]$Previous) {
    $current=@($Servers|ForEach-Object{([string]$(if($_.DNS){$_.DNS}else{$_.Nome})).ToLowerInvariant()}|Sort-Object -Unique)
    [pscustomobject]@{Atuais=$current;Adicionados=@($current|Where-Object{$_ -notin $Previous});Removidos=@($Previous|Where-Object{$_ -notin $current})}
}

function Update-LocalServerInventory($Context,[object[]]$Servers,[string]$Root) {
    $hash=[Security.Cryptography.SHA256]::Create()
    try{$key=([BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($Context.DomainDN.ToLowerInvariant())))).Replace('-','')}finally{$hash.Dispose()}
    $path=Join-Path $Root ('Inventario-Servidores-'+$key+'.json')
    $previous=@();$hasPrevious=$false
    if(Test-Path -LiteralPath $path){
        $saved=Get-Content -LiteralPath $path -Raw -Encoding UTF8|ConvertFrom-Json
        if($saved.Dominio -ne $Context.DomainDN -or $null -eq $saved.Servidores){throw 'REFERENCIA_INVENTARIO_INVALIDA'}
        $previous=@($saved.Servidores);$hasPrevious=$true
    }
    $comparison=Compare-LocalServerInventory $Servers $previous
    $temporary=$path+'.tmp'
    try{
        [ordered]@{Dominio=$Context.DomainDN;ConsultadoEm=(Get-Date).ToString('o');Servidores=$comparison.Atuais}|ConvertTo-Json -Depth 4|Set-Content -LiteralPath $temporary -Encoding UTF8
        Move-Item -LiteralPath $temporary -Destination $path -Force
    }finally{if(Test-Path -LiteralPath $temporary){Remove-Item -LiteralPath $temporary -Force}}
    [pscustomobject]@{PossuiReferencia=$hasPrevious;Adicionados=$(if($hasPrevious){@($comparison.Adicionados)}else{@()});Removidos=$(if($hasPrevious){@($comparison.Removidos)}else{@()})}
}

function Add-LocalServerControls($Context,[object[]]$Servers,$Controls,[string]$Root,[bool]$Planning=$false,[bool]$FilterSelection=$false,[string[]]$SelectedServers=@()) {
    $warnings=[Collections.Generic.List[object]]::new();$results=[Collections.Generic.List[object]]::new()
    $targets=@($Servers|Where-Object{$_.Papel -eq 'SERVIDOR_MEMBRO' -and $_.Ativo -eq $true}|Sort-Object Nome,DN)
    $comparison=$null;$gpo=$null;$scope=@{}
    try{$comparison=Update-LocalServerInventory $Context $targets $Root}catch{$warnings.Add([pscustomobject]@{Etapa='INVENTARIO_LOCAL';Alvo=$Context.DomainName;Codigo='COMPARACAO_INDISPONIVEL'})}
    if($FilterSelection){
        # Selection only narrows a fresh AD inventory; never use client names as WinRM targets.
        $allTargets=$targets
        $targets=@($allTargets|Where-Object{$_.Nome -in $SelectedServers -or $_.DNS -in $SelectedServers})
        foreach($requested in $SelectedServers){
            if(-not @($allTargets|Where-Object{$_.Nome -ieq $requested -or $_.DNS -ieq $requested}).Count){
                $warnings.Add([pscustomobject]@{Etapa='SELECAO_SERVIDORES';Alvo=$requested;Codigo='SERVIDOR_FORA_DO_INVENTARIO_ATUAL'})
            }
        }
    }
    if($targets.Count){
        Write-ReviewStep 'AD_GPO'
        try{$gpo=Get-LocalReviewGpo $Context;Write-ReviewStep 'AD_GPO' -Status 'completed'}catch{Write-ReviewStep 'AD_GPO' -Status 'warning' -Failure $_;$warnings.Add([pscustomobject]@{Etapa='GPO_SERVIDORES';Alvo=$Context.DomainName;Codigo='ESCOPO_GPO_INDETERMINADO'})}
    }
    $index=0
    foreach($server in $targets){
        $index++;$coverage='INDETERMINADO';$reply=$null;$errorCode=$null
        Write-ReviewStep 'AD_LOCAL_SERVER' $server.Nome -Current $index -Total $targets.Count
        Write-Host ('Servidor {0}/{1}: {2}' -f $index,$targets.Count,$server.Nome) -ForegroundColor Cyan
        try{$coverage=Get-LocalReviewCoverage $Context $gpo $server.DN $scope}catch{$coverage='INDETERMINADO'}
        if($coverage -ne 'VINCULO_NO_ESCOPO_NAO_COMPROVA_APLICACAO'){$warnings.Add([pscustomobject]@{Etapa='GPO_SERVIDORES';Alvo=$server.Nome;Codigo=$coverage})}
        if(-not $Planning){
            try{
                # Somente DNS de membros do dominio inventariado; sem IP, credenciais ou comandos configuraveis.
                if(-not $server.DNS -or $server.DNS -notmatch '^[A-Za-z0-9][A-Za-z0-9.-]*$' -or -not $server.DNS.EndsWith('.'+$Context.DomainName,[StringComparison]::OrdinalIgnoreCase)){throw 'DNS_DO_SERVIDOR_INVALIDO'}
                $reply=Invoke-LocalServerQuery $server.DNS
                if($reply.Servidor -ine $server.Nome){throw 'IDENTIDADE_REMOTA_DIVERGENTE'}
            }catch{Write-ReviewStep 'AD_LOCAL_SERVER' $server.Nome 'warning' -Current $index -Total $targets.Count -Failure $_;$reply=$null;$errorCode=Get-SafeError $_;$warnings.Add([pscustomobject]@{Etapa='WINRM_SERVIDORES';Alvo=$server.Nome;Codigo=$errorCode})}
        }
        $ip=if($reply -and @($reply.IPs).Count){@($reply.IPs) -join ', '}else{'Não confirmado pelo servidor'}
        if($reply -and -not @($reply.IPs).Count){$warnings.Add([pscustomobject]@{Etapa='WINRM_SERVIDORES';Alvo=$server.Nome;Codigo='IP_REMOTO_NAO_IDENTIFICADO'})}
        $capturedAt=if($reply){[string]$reply.ConsultadoEm}else{''}
        $notices=@(if($reply -and $reply.PSObject.Properties['Avisos']){$reply.Avisos})
        foreach($notice in $notices){$warnings.Add([pscustomobject]@{Etapa='WINRM_SERVIDORES';Alvo=$server.Nome;Codigo=$notice.Codigo;SID=$notice.SID})}
        foreach($kind in @('usuarios','administradores')){
            $title=if($kind -eq 'usuarios'){'Usuários locais'}else{'Administradores locais — membros diretos'}
            $failure=if($kind -eq 'usuarios'){'USUARIOS_LOCAIS_NAO_CONSULTADOS'}else{'ADMINISTRADORES_LOCAIS_NAO_CONSULTADOS'}
            $partial=-not $reply -or $failure -in @($reply.Falhas)
            $rows=@(if($reply){if($kind -eq 'usuarios'){$reply.Usuarios}else{$reply.Administradores}})
            $target=[pscustomobject]@{Name=$title;SID=[pscustomobject]@{Value='NAO_APLICAVEL'};DistinguishedName=$server.DN}
            $control=New-RegionalControl ('LOCAL-{0:D4}-{1}' -f $index,$kind) ('servidor-local-'+$kind) $title ('Servidores locais — '+$server.Nome+' | '+$ip) $target @($rows) $partial
            $control|Add-Member -NotePropertyName ServidorLocal -NotePropertyValue ([pscustomobject]@{Nome=$server.Nome;DNS=$server.DNS;IP=$ip;ConsultadoEm=$capturedAt})
            $Controls.Add($control)
            if($reply -and $partial){$warnings.Add([pscustomobject]@{Etapa='WINRM_SERVIDORES';Alvo=$server.Nome;Codigo=$failure})}
        }
        $state=if($Planning){'PLANEJADO'}elseif(-not $reply -or @($reply.Falhas).Count){'FALHA_OU_PARCIAL'}elseif($notices.Count){'CONSULTADO_COM_AVISOS'}else{'CONSULTADO'}
        Write-ReviewStep 'AD_LOCAL_SERVER' $server.Nome $(if($state -eq 'CONSULTADO'){'completed'}else{'warning'}) -Current $index -Total $targets.Count
        $server|Add-Member -NotePropertyName ColetaLocal -NotePropertyValue $state -Force
        $results.Add([pscustomobject]@{Nome=$server.Nome;DNS=$server.DNS;IP=$ip;CoberturaGPO=$coverage;ConsultadoEm=$capturedAt;Estado=$state;Codigo=$errorCode})
    }
    [pscustomobject]@{Servidores=@($results.ToArray());Comparacao=$comparison;GPO=$gpo;Avisos=@($warnings.ToArray());Estado=$(if($Planning){'PLANEJADO'}elseif($warnings.Count){'COM_PENDENCIAS'}else{'CONCLUIDO'})}
}
