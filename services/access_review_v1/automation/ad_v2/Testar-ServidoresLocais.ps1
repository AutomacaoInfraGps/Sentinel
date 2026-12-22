$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Coletar-PilotoAD.ps1')
function Assert($Condition,[string]$Message){if(-not $Condition){throw $Message}}
$ctx=New-PilotContext;$ctx.DomainDN='DC=EXEMPLO,DC=invalid';$ctx.DomainName='EXEMPLO.invalid';$ctx.Server='dc.EXEMPLO.invalid'
$servers=@(foreach($name in @('SRV01','SRV02','SRV03')){[pscustomobject]@{Nome=$name;DNS=($name+'.EXEMPLO.invalid');DN=('CN='+$name+',OU=Servidores,'+$ctx.DomainDN);Papel='SERVIDOR_MEMBRO';Ativo=$true}})
$servers+=@([pscustomobject]@{Nome='DC01';DNS='dc.EXEMPLO.invalid';DN=$ctx.DomainDN;Papel='DC';Ativo=$true},[pscustomobject]@{Nome='DESLIGADO';DNS='old.EXEMPLO.invalid';DN=$ctx.DomainDN;Papel='SERVIDOR_MEMBRO';Ativo=$false})
$temp=Join-Path ([IO.Path]::GetTempPath()) ('LOCAL-SERVER-TEST-'+[guid]::NewGuid().ToString('N'))
$null=New-Item -ItemType Directory -Path $temp
try{
    Assert (-not (${function:Initialize-EvidenceDesktop}.ToString() -match '\bRead-Host\b')) 'Preparacao visual aguarda confirmacao manual'
    foreach($field in @('Conta','NomeCompleto','Estado','Descricao','SID','UltimoLogon','SenhaAlteradaEm','Tipo','Origem')){
        foreach($width in @(7,120)){
            $text='#0001 '+$field+': valor do campo'
            $lines=@(Get-EvidenceStyledLines $text $width)
            Assert (($lines.Texto -join '') -eq $text) 'Cor alterou texto ou quebras da evidencia local'
            $green=(@($lines|ForEach-Object{$_.Partes}|Where-Object Cor -eq 'Green'|ForEach-Object Texto) -join '')
            Assert ($green -eq ('#0001 '+$field+':')) ('Campo local sem cor: '+$field)
        }
    }
    # Objetos .NET simulam as propriedades COM reais, sem consultar a SAM ou o AD.
    Add-Type -TypeDefinition @'
public class LocalReviewTestMember {
    public string Name { get; set; }
    public string AdsPath { get; set; }
    public string Class { get; set; }
    public byte[] objectSID { get; set; }
}
public class LocalReviewTestGroup {
    public object[] Members;
    public bool Disposed;
    public LocalReviewTestGroup(object[] members) { Members = members; }
    public object[] Invoke(string method) { return Members; }
    public void Dispose() { Disposed = true; }
}
'@
    & {
        function Resolve-DnsName{[CmdletBinding()]param($Name,$Type,[switch]$DnsOnly) [pscustomobject]@{IPAddress='192.0.2.50'}}
        $script:cimCalls=0;$script:socketSends=0;$script:socketFailures=$false
        $script:socketSources=@{'192.0.2.50'='192.0.2.10';'192.0.2.51'='192.0.2.10'}
        $script:sockets=[Collections.Generic.List[object]]::new()
        function Find-NetRoute{[CmdletBinding()]param($RemoteIPAddress) $script:cimCalls++;throw 'CIM_ACESSO_NEGADO_SIMULADO'}
        function Get-LocalUser{
            [CmdletBinding()]param()
            [pscustomobject]@{Name='Guest';FullName='';Enabled=$false;Description='';SID=[pscustomobject]@{Value='S-1-5-21-1-2-3-501'};LastLogon=$null;PasswordLastSet=$null}
        }
        function Get-LocalGroup{[CmdletBinding()]param($SID) [pscustomobject]@{Name='Administrators'}}
        function Get-LocalGroupMember{[CmdletBinding()]param($Group) throw 'SID_NAO_RESOLVIDO_SIMULADO'}
        function New-Object{
            [CmdletBinding()]param($TypeName,$ArgumentList)
            if($TypeName -eq 'System.Net.Sockets.UdpClient'){
                $socket=[pscustomobject]@{Client=[pscustomobject]@{LocalEndPoint=$null};Disposed=$false}
                $socket|Add-Member ScriptMethod Connect {
                    param($Destination,$Port)
                    Assert ($Port -eq 9) 'Porta de selecao de origem inesperada'
                    if($script:socketFailures){throw 'ROTA_INDISPONIVEL_SIMULADA'}
                    $this.Client.LocalEndPoint=[Net.IPEndPoint]::new([Net.IPAddress]::Parse($script:socketSources[$Destination.ToString()]),50000)
                }
                $socket|Add-Member ScriptMethod Dispose {$this.Disposed=$true}
                $socket|Add-Member ScriptMethod Send {$script:socketSends++;throw 'ENVIO_DE_DATAGRAMA_INDEVIDO'}
                $socket|Add-Member ScriptMethod Receive {throw 'RECEPCAO_DE_DATAGRAMA_INDEVIDA'}
                $script:sockets.Add($socket)
                return $socket
            }
            Assert ($TypeName -eq 'System.DirectoryServices.DirectoryEntry') 'Tipo ADSI inesperado'
            return $script:fakeGroup
        }
        $socketFactory=${function:New-Object}
        $known=[LocalReviewTestMember]::new();$known.Name='Admin';$known.AdsPath='WinNT://EXEMPLO/Admin';$known.Class='user'
        $unknown=[LocalReviewTestMember]::new();$unknown.Name='S-1-5-21-1-2-3-1100';$unknown.AdsPath='WinNT://'+$unknown.Name;$unknown.Class='user'
        foreach($member in @($known,$unknown)){
            $sid=if($member -eq $known){[Security.Principal.SecurityIdentifier]::new('S-1-5-21-1-2-3-1101')}else{[Security.Principal.SecurityIdentifier]::new($unknown.Name)}
            $member.objectSID=[byte[]]::new($sid.BinaryLength);$sid.GetBinaryForm($member.objectSID,0)
        }
        $script:fakeGroup=[LocalReviewTestGroup]::new(@($known,$unknown))
        $read=Get-LocalServerData
        Assert ($read.IPs.Count -eq 1 -and $read.IPs[0] -eq '192.0.2.10') 'IP de origem unico nao selecionado'
        Assert ($read.Usuarios.Count -eq 1 -and $read.Administradores.Count -eq 2 -and $read.Falhas.Count -eq 0) 'SID nao resolvido apagou membros validos ou usuarios'
        $unresolved=@($read.Administradores|Where-Object SID -eq $unknown.Name)
        Assert ($unresolved.Count -eq 1 -and $unresolved[0].Conta -eq 'Membro não identificado') 'SID sem nome nao preservado'
        Assert ($read.Avisos.Count -eq 1 -and $read.Avisos[0].SID -eq $unknown.Name) 'Aviso nao identifica SID'
        Assert ($script:fakeGroup.Disposed) 'Entrada ADSI nao liberada'
        Assert (@($read.Administradores|Where-Object Conta -eq 'EXEMPLO\Admin').Count -eq 1) 'Conta identificada perdeu dominio'
        $bad=[LocalReviewTestMember]::new();$bad.objectSID=[byte[]]@(0)
        $script:fakeGroup=[LocalReviewTestGroup]::new(@($bad,$known,$unknown))
        $read=Get-LocalServerData
        Assert ($read.Administradores.Count -eq 2 -and 'ADMINISTRADORES_LOCAIS_NAO_CONSULTADOS' -in $read.Falhas) 'Membro ilegivel impediu leitura dos seguintes ou escondeu falha'
        function New-Object{[CmdletBinding()]param($TypeName,$ArgumentList) throw 'ACESSO_ADSI_NEGADO_SIMULADO'}
        $read=Get-LocalServerData
        Assert ($read.Usuarios.Count -eq 1 -and $read.Administradores.Count -eq 0 -and $read.Falhas.Count -eq 1) 'Falha real ADSI apagou usuarios ou virou grupo vazio valido'
        Set-Item -LiteralPath Function:New-Object -Value $socketFactory
        function Get-LocalGroupMember{[CmdletBinding()]param($Group) return @()}
        $read=Get-LocalServerData
        Assert ($read.Falhas.Count -eq 0 -and $read.Avisos.Count -eq 0) 'Grupo vazio tentou fallback desnecessario'
        foreach($invalid in @('127.0.0.1','169.254.1.2','0.0.0.0','224.0.0.1','::1')){
            $script:socketSources['192.0.2.50']=$invalid
            Assert (@((Get-LocalServerData).IPs).Count -eq 0) ('Origem nao elegivel aceita: '+$invalid)
        }
        function Resolve-DnsName{[CmdletBinding()]param($Name,$Type,[switch]$DnsOnly) [pscustomobject]@{IPAddress='192.0.2.50'};[pscustomobject]@{IPAddress='192.0.2.51'}}
        $script:socketSources=@{'192.0.2.50'='192.0.2.10';'192.0.2.51'='192.0.2.11'}
        Assert (@((Get-LocalServerData).IPs).Count -eq 0) 'Rotas ambiguas selecionaram primeiro IP arbitrariamente'
        $script:socketSources['192.0.2.51']='192.0.2.10'
        Assert ((Get-LocalServerData).IPs.Count -eq 1) 'Dois destinos do coletor com mesma origem geraram lista de IPs'
        $script:socketFailures=$true
        $read=Get-LocalServerData
        Assert ($read.IPs.Count -eq 0 -and $read.Usuarios.Count -eq 1 -and $read.Falhas.Count -eq 0) 'Falha de rota interrompeu consulta local'
        Assert ($script:cimCalls -eq 0 -and $script:socketSends -eq 0) 'Selecao de origem dependeu de CIM ou enviou datagramas'
        Assert (@($script:sockets|Where-Object {-not $_.Disposed}).Count -eq 0) 'Socket nao encerrado apos sucesso ou erro'
    }
    & {
        function Import-Module{[CmdletBinding()]param($Name)}
        function Get-GPO{[CmdletBinding()]param($Guid,$Domain,$Server) [pscustomobject]@{Id=[guid]'11111111-1111-1111-1111-111111111111';DisplayName='GPO teste';GpoStatus='AllSettingsEnabled';WmiFilter=$null}}
        function Get-GPOReport{[CmdletBinding()]param($Guid,$Domain,$Server,$ReportType) '<GPO><LinksTo><SOMPath>EXEMPLO.invalid/Servidores</SOMPath><Enabled>true</Enabled></LinksTo></GPO>'}
        function Get-GPPermission{[CmdletBinding()]param($Guid,$Domain,$Server,[switch]$All) [pscustomobject]@{Permission='GpoApply';Trustee=[pscustomobject]@{Sid=[pscustomobject]@{Value='S-1-5-11'}}}}
        $read=Get-LocalReviewGpo $ctx
        Assert (-not $read.FiltroAdicional -and $read.Nome -eq 'GPO teste') 'GPO simples nao lida'
        function Get-GPOReport{[CmdletBinding()]param($Guid,$Domain,$Server,$ReportType) '<GPO><LinksTo><SOMPath>Site-teste</SOMPath><Enabled>true</Enabled></LinksTo></GPO>'}
        Assert ((Get-LocalReviewGpo $ctx).FiltroAdicional) 'Vinculo de site tratado como dominio/OU'
    }
    $cache=@{};$script:scopeCalls=0
    function Get-GPInheritance{
        [CmdletBinding()]param($Target,$Domain,$Server)
        $script:scopeCalls++
        [pscustomobject]@{InheritedGpoLinks=@([pscustomobject]@{Enabled=$true;GpoId=[guid]'11111111-1111-1111-1111-111111111111'})}
    }
    $gpo=[pscustomobject]@{Id=[guid]'11111111-1111-1111-1111-111111111111';Estado='AllSettingsEnabled';FiltroAdicional=$false}
    Assert ((Get-LocalReviewCoverage $ctx $gpo $servers[0].DN $cache) -eq 'VINCULO_NO_ESCOPO_NAO_COMPROVA_APLICACAO') 'Vinculo nao reconhecido'
    $null=Get-LocalReviewCoverage $ctx $gpo $servers[1].DN $cache
    Assert ($script:scopeCalls -eq 1) 'Heranca nao reutilizada por OU'
    $gpo.FiltroAdicional=$true
    Assert ((Get-LocalReviewCoverage $ctx $gpo $servers[0].DN @{}) -eq 'INDETERMINADO_FILTROS_ADICIONAIS') 'Filtro tratado como aplicacao comprovada'
    $gpo.FiltroAdicional=$false
    $gpo.Id=[guid]'22222222-2222-2222-2222-222222222222'
    Assert ((Get-LocalReviewCoverage $ctx $gpo $servers[0].DN @{}) -eq 'FORA_DOS_VINCULOS_DA_GPO') 'Ausencia de vinculo nao detectada'
    $gpo.Estado='ComputerSettingsDisabled'
    Assert ((Get-LocalReviewCoverage $ctx $gpo $servers[0].DN @{}) -eq 'COMPUTADOR_DESABILITADO_NA_GPO') 'GPO de computador desabilitada ignorada'
    # Todos os cmdlets de rede sao substituidos; nenhum AD/WinRM/desktop real.
    function Get-LocalReviewGpo{throw 'MODULO_AUSENTE_SIMULADO'}
    $script:queries=[Collections.Generic.List[string]]::new()
    function Invoke-LocalServerQuery([string]$Computer){
        $script:queries.Add($Computer)
        if($Computer -like 'SRV02.*'){throw [UnauthorizedAccessException]::new('teste')}
        [pscustomobject]@{Servidor=$Computer.Split('.')[0];IPs=@('192.0.2.10');ConsultadoEm='2026-12-03T06:00:00-03:00';Usuarios=@([pscustomobject]@{Conta='Guest';Estado='Desabilitada';SID='S-1-5-21-1-2-3-501'});Administradores=@();Falhas=@()}
    }
    $controls=[Collections.Generic.List[object]]::new()
    $result=Add-LocalServerControls $ctx $servers $controls $temp
    Assert ($script:queries.Count -eq 3 -and $controls.Count -eq 6) 'GPO ausente ou erro WinRM interrompeu outros servidores; DC/desativado consultado'
    Assert ($result.Servidores[2].Estado -eq 'CONSULTADO') 'Servidor apos erro nao consultado'
    Assert (@($controls|Where-Object ConsultaParcial).Count -eq 2) 'Falha de conexao nao preservada nos dois controles'
    Assert ($controls[1].Quantidade -eq 0 -and -not $controls[1].ConsultaParcial) 'Grupo vazio valido confundido com erro'
    Assert ($controls[0].Registros[0].Estado -eq 'Desabilitada') 'Usuario desativado filtrado'
    $head=@(Get-RegionalHeader @{Dominio='EXEMPLO.invalid';Coletor='COLETOR'} $controls[0]) -join '|'
    Assert ($head.Contains('Servidor: SRV01 | IP: 192.0.2.10') -and $head.Contains('03/12/2026')) 'Cabecalho perdeu identidade ou horario'
    $styled=@(Get-EvidenceStyledLines 'Servidor: SRV01 | IP: 192.0.2.10' 120)
    Assert (@($styled[0].Partes|Where-Object{$_.Texto -eq 'Servidor:' -and $_.Cor -eq 'Green'}).Count -eq 1) 'Cor do cabecalho fora do padrao'
    Assert (-not $result.Comparacao.PossuiReferencia) 'Primeira consulta inventou comparacao anterior'
    $controls=[Collections.Generic.List[object]]::new()
    $second=Add-LocalServerControls $ctx @($servers[0]) $controls $temp $true
    Assert ($second.Comparacao.PossuiReferencia -and @($second.Comparacao.Removidos).Count -eq 2) 'Remocoes nao detectadas'
    Assert ($script:queries.Count -eq 3) 'Planejamento abriu WinRM'
    $beforeSelection=$script:queries.Count
    $selectedControls=[Collections.Generic.List[object]]::new()
    $selected=Add-LocalServerControls $ctx $servers $selectedControls $temp -FilterSelection $true -SelectedServers @('srv03')
    Assert ($script:queries.Count -eq ($beforeSelection+1) -and $selectedControls.Count -eq 2) 'Selecao consultou servidor fora do pedido'
    Assert ($selected.Servidores[0].Nome -eq 'SRV03') 'Selecao trocou o alvo'
    Assert (@($selected.Comparacao.Removidos).Count -eq 0) 'Coleta parcial reduziu o inventario completo'
    $noneControls=[Collections.Generic.List[object]]::new()
    $none=Add-LocalServerControls $ctx $servers $noneControls $temp -FilterSelection $true -SelectedServers @()
    Assert ($script:queries.Count -eq ($beforeSelection+1) -and $noneControls.Count -eq 0) 'Somente AD abriu WinRM'
    $unknown=Add-LocalServerControls $ctx $servers $noneControls $temp -FilterSelection $true -SelectedServers @('externo.example.invalid')
    Assert ($script:queries.Count -eq ($beforeSelection+1)) 'Alvo externo foi consultado'
    Assert (@($unknown.Avisos|Where-Object Codigo -eq 'SERVIDOR_FORA_DO_INVENTARIO_ATUAL').Count -eq 1) 'Alvo removido nao gerou aviso'
    $delta=Compare-LocalServerInventory @($servers[2]) @('srv01.exemplo.invalid')
    Assert ($delta.Adicionados[0] -eq 'srv03.exemplo.invalid' -and $delta.Removidos[0] -eq 'srv01.exemplo.invalid') 'Adicoes/remocoes incorretas'
    & {
        $bad=[pscustomobject]@{Nome='EXTERNO';DNS='nao-autorizado.invalid';DN=('CN=EXTERNO,OU=Servidores,'+$ctx.DomainDN);Papel='SERVIDOR_MEMBRO';Ativo=$true}
        $count=$script:queries.Count;$ctl=[Collections.Generic.List[object]]::new()
        $null=Add-LocalServerControls $ctx @($bad) $ctl $temp
        Assert ($script:queries.Count -eq $count -and $ctl[0].ConsultaParcial) 'Destino fora do dominio consultado'
    }
    & {
        function Invoke-LocalServerQuery{[pscustomobject]@{Servidor='SRV01';IPs=@('192.0.2.1');ConsultadoEm='2026-12-03';Usuarios=@([pscustomobject]@{Conta='Administrator'});Administradores=@();Falhas=@('ADMINISTRADORES_LOCAIS_NAO_CONSULTADOS')}}
        $ctl=[Collections.Generic.List[object]]::new();$null=Add-LocalServerControls $ctx @($servers[0]) $ctl $temp
        Assert (-not $ctl[0].ConsultaParcial -and $ctl[1].ConsultaParcial) 'Falha parcial apagou usuarios validos ou virou grupo vazio'
    }
    & {
        function Invoke-LocalServerQuery{[pscustomobject]@{Servidor='SRV01';IPs=@('192.0.2.1');ConsultadoEm='2026-12-04';Usuarios=@();Administradores=@([pscustomobject]@{Conta='Membro não identificado';Tipo='Não identificado';Origem='Não identificada';SID='S-1-5-21-1-2-3-1100'});Falhas=@();Avisos=@([pscustomobject]@{Codigo='ADMINISTRADOR_NAO_IDENTIFICADO';SID='S-1-5-21-1-2-3-1100'})}}
        $ctl=[Collections.Generic.List[object]]::new();$result=Add-LocalServerControls $ctx @($servers[0]) $ctl $temp
        Assert ($result.Servidores[0].Estado -eq 'CONSULTADO_COM_AVISOS' -and -not $ctl[1].ConsultaParcial) 'Aviso de identidade virou falha de leitura'
        Assert ($ctl[1].Quantidade -eq 1 -and @($result.Avisos|Where-Object {$_.PSObject.Properties['SID'] -and $_.SID -eq 'S-1-5-21-1-2-3-1100'}).Count -eq 1) 'SID omitido do controle ou aviso'
        function Invoke-LocalServerQuery{[pscustomobject]@{Servidor='SRV01';IPs=@('192.0.2.1');ConsultadoEm='2026-12-04';Usuarios=@();Administradores=@([pscustomobject]@{Conta='Admin'});Falhas=@('ADMINISTRADORES_LOCAIS_NAO_CONSULTADOS')}}
        $ctl=[Collections.Generic.List[object]]::new();$null=Add-LocalServerControls $ctx @($servers[0]) $ctl $temp
        Assert ($ctl[1].ConsultaParcial -and $ctl[1].Quantidade -eq 1) 'Retorno parcial perdeu membros recuperados'
    }
    # Exercita limpeza e timeout do job sem estabelecer conexao.
    & {
        function Invoke-LocalServerQuery{[pscustomobject]@{Servidor='SRV01';IPs=@();ConsultadoEm='2026-12-07';Usuarios=@([pscustomobject]@{Conta='Guest'});Administradores=@();Falhas=@()}}
        $ctl=[Collections.Generic.List[object]]::new();$result=Add-LocalServerControls $ctx @($servers[0]) $ctl $temp
        Assert ($ctl[0].Quantidade -eq 1 -and -not $ctl[0].ConsultaParcial) 'IP nao confirmado apagou consulta valida'
        Assert (@($result.Avisos|Where-Object Codigo -eq 'IP_REMOTO_NAO_IDENTIFICADO').Count -eq 1) 'Origem nao confirmada ficou sem aviso'
    }
    & {
        $script:stopped=$false;$script:removed=$false
        function New-PSSessionOption{param($OpenTimeout,$OperationTimeout) @{}}
        function Invoke-Command{[CmdletBinding()]param($ComputerName,$Authentication,$SessionOption,[switch]$AsJob,$ScriptBlock,$ArgumentList) $script:collectorArgument=$ArgumentList;[pscustomobject]@{Id=1}}
        function Wait-Job{param($Job,$Timeout) return $null}
        function Stop-Job{param($Job,$ErrorAction) $script:stopped=$true}
        function Remove-Job{param($Job,[switch]$Force,$ErrorAction) $script:removed=$true}
        # Restaura apenas a funcao de producao para este teste de transporte.
        . (Join-Path $PSScriptRoot 'Coleta-ServidoresLocais.ps1')
        try{$null=Invoke-LocalServerQuery 'srv.EXEMPLO.invalid' 1;throw 'TIMEOUT_IGNORADO'}catch{Assert ($_.Exception -is [TimeoutException]) 'Timeout nao propagado'}
        Assert ($script:stopped -and $script:removed) 'Job nao encerrado apos timeout'
        function Wait-Job{param($Job,$Timeout) return $Job}
        function Receive-Job{[CmdletBinding()]param($Job) [pscustomobject]@{Servidor='SRV01';IPs=@('192.0.2.1');ConsultadoEm='2026-12-03';Usuarios=@();Administradores=@();Falhas=@()}}
        $reply=Invoke-LocalServerQuery 'srv.EXEMPLO.invalid' 1
        Assert ($reply.Servidor -eq 'SRV01') 'Resposta valida do job nao retornada'
        Assert ($script:collectorArgument -eq ($env:COMPUTERNAME+'.EXEMPLO.invalid')) 'Destino coletor nao enviado ao servidor remoto'
        function Start-Job{[CmdletBinding()]param($ScriptBlock,$ArgumentList) $script:collectorArgument=$ArgumentList;$script:startedLocal=$true;[pscustomobject]@{Id=2}}
        function Invoke-Command{[CmdletBinding()]param($ComputerName,$Authentication,$SessionOption,[switch]$AsJob,$ScriptBlock,$ArgumentList) throw 'WINRM_LOCAL_INDEVIDO'}
        $script:startedLocal=$false
        $null=Invoke-LocalServerQuery ($env:COMPUTERNAME+'.EXEMPLO.invalid') 1
        Assert ($script:startedLocal) 'Coletor nao consultado localmente'
        Assert ($script:collectorArgument -eq ($env:COMPUTERNAME+'.EXEMPLO.invalid')) 'Consulta local perdeu destino de rota'
        function Receive-Job{[CmdletBinding()]param($Job) [pscustomobject]@{Servidor='SRV01'}}
        try{$null=Invoke-LocalServerQuery ($env:COMPUTERNAME+'.EXEMPLO.invalid') 1;throw 'ACEITOU_RESPOSTA_INCOMPLETA'}catch{Assert ($_.Exception.Message -eq 'RESPOSTA_WINRM_INVALIDA') 'Resposta incompleta nao validada'}
    }
    & {
        . (Join-Path $PSScriptRoot 'Coletar-ServidoresLocais.ps1')
        function Import-Module{[CmdletBinding()]param($Name)}
        function Get-ADDomain{[CmdletBinding()]param($Server) [pscustomobject]@{DistinguishedName='DC=EXEMPLO,DC=invalid';DNSRoot='EXEMPLO.invalid';PDCEmulator='dc.EXEMPLO.invalid'}}
        function Get-ReviewServers($Context){return @($servers[0],$servers[1])}
        function Get-LocalReviewGpo{throw 'GPO_INDISPONIVEL_SIMULADA'}
        function Invoke-LocalServerQuery([string]$Computer){
            if($Computer -like 'SRV02.*'){throw [UnauthorizedAccessException]::new('teste')}
            [pscustomobject]@{Servidor='SRV01';IPs=@('192.0.2.10');ConsultadoEm='2026-12-04T06:00:00-03:00';
                Usuarios=@([pscustomobject]@{Conta='Guest';NomeCompleto='';Estado='Desabilitada';Descricao='=FORMULA_NAO_EXECUTAR()';SID='S-1-5-21-1-2-3-501';UltimoLogon='Não informado';SenhaAlteradaEm='Não informado'});
                Administradores=@();Falhas=@()}
        }
        $root=Join-Path $temp 'cli'
        $cli=Invoke-LocalServersCollection -OutputRoot $root
        $read=Get-Content -LiteralPath (Join-Path $cli.Pasta 'Resultado-ServidoresLocais.json') -Raw -Encoding UTF8|ConvertFrom-Json
        Assert ($read.Estado -eq 'COM_PENDENCIAS' -and $read.Execucao.InventarioConcluido) 'CLI perdeu falhas ou inventario'
        Assert ($read.Controles.Count -eq 4 -and $read.ColetaServidoresLocais.Servidores.Count -eq 2) 'CLI nao processou todos os alvos'
        Assert (@(Get-ChildItem -LiteralPath $cli.Pasta -Filter '*.png').Count -eq 0) 'CLI criou prints'
        $csv=@(Import-Csv -LiteralPath (Join-Path $cli.Pasta 'Servidores.csv') -Delimiter ';')
        Assert ($csv[0].Administradores -eq '0' -and $csv[1].Administradores -eq 'NAO_CONCLUIDO') 'CSV confundiu falha com grupo vazio'
        $usersCsv=@(Import-Csv -LiteralPath (Join-Path $cli.Pasta 'Usuarios-Locais.csv') -Delimiter ';')
        Assert ($usersCsv.Count -eq 1 -and $usersCsv[0].Descricao.StartsWith("'=")) 'CSV nao neutralizou formula'
        Assert (@(Get-Content -LiteralPath (Join-Path $cli.Pasta 'Administradores-Locais.csv')).Count -eq 1) 'CSV vazio perdeu cabecalho'
        & {
            function Invoke-LocalServerQuery([string]$Computer){
                [pscustomobject]@{Servidor=$Computer.Split('.')[0];IPs=@('192.0.2.10');ConsultadoEm='2026-12-04T06:00:00-03:00';Usuarios=@();
                    Administradores=@([pscustomobject]@{Conta='Membro não identificado';Tipo='Não identificado';Origem='Não identificada';SID='S-1-5-21-1-2-3-1100'});
                    Falhas=@();Avisos=@([pscustomobject]@{Codigo='ADMINISTRADOR_NAO_IDENTIFICADO';SID='S-1-5-21-1-2-3-1100'})}
            }
            $withNotice=Invoke-LocalServersCollection -OutputRoot (Join-Path $temp 'cli-notices')
            $adminCsv=@(Import-Csv -LiteralPath (Join-Path $withNotice.Pasta 'Administradores-Locais.csv') -Delimiter ';')
            $warningCsv=@(Import-Csv -LiteralPath (Join-Path $withNotice.Pasta 'Avisos.csv') -Delimiter ';')
            Assert ($adminCsv.Count -eq 2 -and $adminCsv[0].SID -eq 'S-1-5-21-1-2-3-1100') 'CSV perdeu membro nao identificado'
            Assert (@($warningCsv|Where-Object SID -eq 'S-1-5-21-1-2-3-1100').Count -eq 2) 'CSV perdeu SID do aviso'
            $noticeSummary=Get-Content -LiteralPath (Join-Path $withNotice.Pasta 'Resumo.txt') -Raw -Encoding UTF8
            Assert ($noticeSummary.Contains('Servidores consultados integralmente: 2') -and $noticeSummary.Contains('Servidores com falha/parcial: 0')) 'Resumo confundiu aviso de identidade com falha de leitura'
        }
        $manifest=Get-Content -LiteralPath (Join-Path $cli.Pasta 'Manifesto.json') -Raw -Encoding UTF8|ConvertFrom-Json
        foreach($entry in $manifest.Arquivos.PSObject.Properties){Assert ((Get-FileHash -LiteralPath (Join-Path $cli.Pasta $entry.Name)).Hash -eq $entry.Value) 'Hash divergente no manifesto'}
        $baseline=Get-ChildItem -LiteralPath $root -Filter 'Inventario-Servidores-*.json'
        $hashBefore=(Get-FileHash -LiteralPath $baseline.FullName).Hash
        function Get-ReviewServers($Context){throw 'INVENTARIO_NAO_DISPONIVEL'}
        $failed=Invoke-LocalServersCollection -OutputRoot $root
        $read=Get-Content -LiteralPath (Join-Path $failed.Pasta 'Resultado-ServidoresLocais.json') -Raw -Encoding UTF8|ConvertFrom-Json
        Assert ($read.Estado -eq 'FALHA' -and -not $read.Execucao.InventarioConcluido) 'Descoberta falhou sem sinalizar'
        Assert ((Get-FileHash -LiteralPath $baseline.FullName).Hash -eq $hashBefore) 'Descoberta com falha sobrescreveu referencia'
    }
    Write-Output 'OK: cobertura, cache, fallback, continuidade, contas desativadas, grupo vazio, falha parcial, inventario, timeout, CLI, CSV seguro e manifesto. Sem AD/rede/GUI.'
}finally{
    $resolved=[IO.Path]::GetFullPath($temp)
    if($resolved.StartsWith([IO.Path]::GetTempPath(),[StringComparison]::OrdinalIgnoreCase) -and (Split-Path $resolved -Leaf).StartsWith('LOCAL-SERVER-TEST-')){Remove-Item -LiteralPath $resolved -Recurse -Force}
}
