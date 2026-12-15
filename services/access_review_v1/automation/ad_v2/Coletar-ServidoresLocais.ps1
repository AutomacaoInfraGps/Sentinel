[CmdletBinding()]
param([string]$ServidorAD='',[string]$PastaSaida='')
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Coletar-PilotoAD.ps1') -ServidorAD $ServidorAD -PastaSaida $PastaSaida

function Export-LocalReviewCsv([object[]]$Rows,[string[]]$Columns,[string]$Path) {
    $data=@(foreach($row in $Rows){
        $safe=[ordered]@{}
        foreach($column in $Columns){
            $value=if($row.PSObject.Properties[$column]){$row.$column}else{''}
            # Campos vindos das contas nao podem virar formulas ao abrir no Excel.
            if($value -is [string] -and $value -match '^\s*[=+@-]'){$value="'"+$value}
            $safe[$column]=$value
        }
        [pscustomobject]$safe
    })
    if($data.Count){$data|Export-Csv -LiteralPath $Path -Delimiter ';' -NoTypeInformation -Encoding UTF8}
    else{
        $empty=[ordered]@{};foreach($column in $Columns){$empty[$column]=''}
        [pscustomobject]$empty|ConvertTo-Csv -Delimiter ';' -NoTypeInformation|Select-Object -First 1|Set-Content -LiteralPath $Path -Encoding UTF8
    }
}

function Invoke-LocalServersCollection([string]$DC='',[string]$OutputRoot='') {
    if(-not $OutputRoot){$OutputRoot=Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Revisao-ServidoresLocais'}
    $OutputRoot=[IO.Path]::GetFullPath($OutputRoot)
    $id=[guid]::NewGuid().ToString('N')
    $folder=Join-Path $OutputRoot ((Get-Date -Format 'yyyyMMdd-HHmmss')+'-'+$id.Substring(0,8))
    $null=New-Item -ItemType Directory -Path $folder -Force
    $meta=[ordered]@{Id=$id;Modalidade='TESTE_CONSULTA_SERVIDORES_LOCAIS';Classificacao='RESTRITA';Inicio=(Get-Date).ToString('o');Fim=$null;
        Coletor=$env:COMPUTERNAME;Identidade=[Security.Principal.WindowsIdentity]::GetCurrent().Name;Dominio=$null;DC=$null;InventarioConcluido=$false}
    $inventory=@();$controls=[Collections.Generic.List[object]]::new();$local=$null;$fatal=$null
    try{
        Import-Module ActiveDirectory -ErrorAction Stop
        $query=@{ErrorAction='Stop'};if($DC){$query.Server=$DC}
        $domain=Get-ADDomain @query
        if(-not $DC){$DC=$domain.PDCEmulator}
        $meta.Dominio=$domain.DNSRoot;$meta.DC=$DC
        $ctx=New-PilotContext;$ctx.DomainDN=$domain.DistinguishedName;$ctx.DomainName=$domain.DNSRoot;$ctx.Server=$DC
        Write-Host 'Descobrindo servidores no AD; somente consultas, sem capturas ou documentos.' -ForegroundColor Cyan
        $inventory=@(Get-ReviewServers $ctx)
        $meta.InventarioConcluido=$true
        $local=Add-LocalServerControls $ctx $inventory $controls $OutputRoot
    }catch{
        $fatal=[pscustomobject]@{Etapa='DESCOBERTA_OU_COLETA';Alvo='SERVIDORES_LOCAIS';Codigo=(Get-SafeError $_)}
    }
    $meta.Fim=(Get-Date).ToString('o')
    $warnings=@(if($local){$local.Avisos};if($fatal){$fatal})
    $results=@(if($local){$local.Servidores})
    $users=@();$administrators=@();$summary=@()
    foreach($server in $results){
        $blocks=@($controls|Where-Object{$_.ServidorLocal.DNS -eq $server.DNS})
        $userBlock=@($blocks|Where-Object TipoEvidencia -eq 'servidor-local-usuarios')[0]
        $adminBlock=@($blocks|Where-Object TipoEvidencia -eq 'servidor-local-administradores')[0]
        foreach($record in $userBlock.Registros){
            $users+=[pscustomobject]@{Servidor=$server.Nome;IP=$server.IP;Conta=$record.Conta;NomeCompleto=$record.NomeCompleto;Estado=$record.Estado;Descricao=$record.Descricao;SID=$record.SID;UltimoLogon=$record.UltimoLogon;SenhaAlteradaEm=$record.SenhaAlteradaEm}
        }
        foreach($record in $adminBlock.Registros){
            $administrators+=[pscustomobject]@{Servidor=$server.Nome;IP=$server.IP;Conta=$record.Conta;Tipo=$record.Tipo;Origem=$record.Origem;SID=$record.SID}
        }
        $summary+=[pscustomobject]@{Servidor=$server.Nome;DNS=$server.DNS;IP=$server.IP;Estado=$server.Estado;CoberturaGPO=$server.CoberturaGPO;
            Usuarios=$(if($userBlock.ConsultaParcial){'NAO_CONCLUIDO'}else{$userBlock.Quantidade});Administradores=$(if($adminBlock.ConsultaParcial){'NAO_CONCLUIDO'}else{$adminBlock.Quantidade});Consulta=$server.ConsultadoEm}
    }
    $state=if($fatal){'FALHA'}elseif($warnings.Count){'COM_PENDENCIAS'}elseif(-not $results.Count){'SEM_SERVIDORES_ELEGIVEIS'}else{'CONCLUIDO'}
    $report=[ordered]@{Execucao=$meta;Estado=$state;InventarioServidores=$inventory;ColetaServidoresLocais=$local;Controles=@($controls.ToArray());Avisos=$warnings}
    $jsonPath=Join-Path $folder 'Resultado-ServidoresLocais.json'
    $report|ConvertTo-Json -Depth 18|Set-Content -LiteralPath $jsonPath -Encoding UTF8
    Export-LocalReviewCsv $summary @('Servidor','DNS','IP','Estado','CoberturaGPO','Usuarios','Administradores','Consulta') (Join-Path $folder 'Servidores.csv')
    Export-LocalReviewCsv $users @('Servidor','IP','Conta','NomeCompleto','Estado','Descricao','SID','UltimoLogon','SenhaAlteradaEm') (Join-Path $folder 'Usuarios-Locais.csv')
    Export-LocalReviewCsv $administrators @('Servidor','IP','Conta','Tipo','Origem','SID') (Join-Path $folder 'Administradores-Locais.csv')
    Export-LocalReviewCsv $warnings @('Etapa','Alvo','Codigo','SID') (Join-Path $folder 'Avisos.csv')
    $lines=@('Classificacao: RESTRITA',('Estado: '+$state),('Inicio: '+$meta.Inicio),('Fim: '+$meta.Fim),('Inventario AD concluido: '+$meta.InventarioConcluido),
        ('Servidores consultados integralmente: '+@($results|Where-Object Estado -in @('CONSULTADO','CONSULTADO_COM_AVISOS')).Count),
        ('Servidores consultados com aviso de identidade: '+@($results|Where-Object Estado -eq 'CONSULTADO_COM_AVISOS').Count),
        ('Servidores com falha/parcial: '+@($results|Where-Object Estado -eq 'FALHA_OU_PARCIAL').Count),
        ('Total de alvos elegiveis: '+$results.Count),('Usuarios retornados: '+$users.Count),('Membros de Administradores retornados: '+$administrators.Count),('Avisos: '+$warnings.Count),
        'A contagem de registros e apenas dos retornos obtidos; consulte pendencias antes de considerar o escopo completo.',
        'DCs/RODCs, contas de computador desativadas e candidatos sem confirmacao de sistema servidor nao sao consultados.',
        'Falhas da GPO nao impedem WinRM; vinculo nao comprova aplicacao efetiva.',
        'Teste tecnico sem prints; nao representa revisao visual final.')
    $lines|Set-Content -LiteralPath (Join-Path $folder 'Resumo.txt') -Encoding UTF8
    foreach($warning in $warnings){
        $detail=if($warning.PSObject.Properties['SID']){' | '+$warning.SID}else{''}
        Write-Warning ($warning.Etapa+' | '+$warning.Alvo+' | '+$warning.Codigo+$detail)
    }
    Write-Host ($lines -join [Environment]::NewLine)
    $hashes=[ordered]@{}
    foreach($file in @(Get-ChildItem -LiteralPath $folder -File)){$hashes[$file.Name]=(Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash}
    [ordered]@{Classificacao='RESTRITA';Arquivos=$hashes;Observacao='Hashes para integridade, nao assinatura digital.'}|ConvertTo-Json -Depth 4|Set-Content -LiteralPath (Join-Path $folder 'Manifesto.json') -Encoding UTF8
    Write-Host ('Pasta de resultados: '+$folder) -ForegroundColor Cyan
    return [pscustomobject]@{Pasta=$folder;Estado=$state}
}

if($MyInvocation.InvocationName -ne '.'){
    $result=Invoke-LocalServersCollection -DC $ServidorAD -OutputRoot $PastaSaida
    if($result.Estado -ne 'CONCLUIDO'){exit 2}
}
