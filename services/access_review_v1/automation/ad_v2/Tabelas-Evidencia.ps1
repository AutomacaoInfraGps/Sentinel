Set-StrictMode -Version Latest

function ConvertTo-AuditTableRow([string[]]$Cells,[int[]]$Widths,[string]$Color='White',[bool]$LabelColumn=$false) {
    $wrapped=@(for($i=0;$i -lt $Cells.Count;$i++){
        $lines=@(foreach($line in ($Cells[$i] -split "`r?`n")){Split-EvidenceText $line $Widths[$i]})
        [pscustomobject]@{Linhas=$lines}
    })
    $height=($wrapped|ForEach-Object{$_.Linhas.Count}|Measure-Object -Maximum).Maximum
    for($n=0;$n -lt $height;$n++){
        $parts=@(for($i=0;$i -lt $Cells.Count;$i++){
            $value=if($n -lt $wrapped[$i].Linhas.Count){$wrapped[$i].Linhas[$n]}else{''}
            ([string]$value).PadRight($Widths[$i])
        })
        $text='| '+($parts -join ' | ')+' |'
        $styles=@([pscustomobject]@{Texto=$text;Cor=$Color})
        if($LabelColumn){$styles=@([pscustomobject]@{Texto='| ';Cor='White'},[pscustomobject]@{Texto=$parts[0];Cor='Cyan'},[pscustomobject]@{Texto=(' | '+(($parts|Select-Object -Skip 1) -join ' | ')+' |');Cor='White'})}
        [pscustomobject]@{Texto=$text;Partes=$styles}
    }
}
function Add-AuditTablePage($Pages,[object[]]$Prefix,$Body,$Indices) {
    if(-not $Body.Count){return}
    $styled=@($Prefix)+@($Body.ToArray())
    $start=1
    if($Pages.Count){$start=$Pages[$Pages.Count-1].Fim+1}
    $Pages.Add([pscustomobject]@{Inicio=$start;Fim=($start+$styled.Count-1);Linhas=@($styled|ForEach-Object{$_.Texto});Estilos=$styled;Registros=@($Indices.Keys|Sort-Object)})
}
function Get-AuditTablePages([object[]]$Records,[int]$Width,[int]$Capacity,[string]$DomainDN='') {
    $pages=[Collections.Generic.List[object]]::new()
    $body=[Collections.Generic.List[object]]::new();$indices=@{}
    $isAcl=[bool]$Records[0].PSObject.Properties['Direitos']
    $groups=[ordered]@{}
    for($i=0;$i -lt $Records.Count;$i++){
        $r=$Records[$i]
        # A chave usa o SID, nao somente o nome do principal. Nenhuma ACE e deduplicada.
        $key=if($isAcl){ConvertTo-Json -InputObject @($r.Alvo,$r.Classe,$r.SIDPrincipal) -Compress}else{'MEMBROS'}
        if(-not $groups.Contains($key)){$groups[$key]=[Collections.Generic.List[object]]::new()}
        $groups[$key].Add([pscustomobject]@{Indice=($i+1);Registro=$r})
    }
    foreach($group in $groups.Values){
        $r=$group[0].Registro
        $compact=$false;$combinedNames=$false;$sameParent=$false;$baseDN=''
        $available=$Width-16
        if($isAcl){
            $widths=@(5,($available-35),8,9,13)
            $titles=@('Regra','Permissão / aplicação','Acesso','Origem','Herança')
            $context=@(('Local: '+(ConvertTo-RelativeADPath ([string]$r.Alvo) $DomainDN)),('Classe: '+$r.Classe),('Principal: '+$r.Principal),('SIDPrincipal: '+$r.SIDPrincipal))
            $fixed=@($group|Where-Object{$_.Registro.Tipo -ne $r.Tipo -or $_.Registro.Herdada -ne $r.Herdada -or $_.Registro.Heranca -ne $r.Heranca})
            if(-not $fixed.Count){
                $compact=$true
                $available=$Width-10
                $rightsWidth=[int](($available-5)*0.42)
                $widths=@(5,$rightsWidth,($available-5-$rightsWidth))
                $titles=@('Regra','Direitos','Permissão específica / aplicação')
                $context+=('Acesso: '+$r.Tipo+' | Origem: '+$(if($r.Herdada){'Herdada'}else{'Explícita'})+' | Herança: '+$r.Heranca)
            }
        }else{
            $nameWidth=[Math]::Max(8,[int]($available*0.22));$loginWidth=[Math]::Max(8,[int]($available*0.18))
            $widths=@(5,$nameWidth,$loginWidth,7,($available-12-$nameWidth-$loginWidth))
            $titles=@('N.','Nome','Login','Tipo','Origem / associação / DN')
            $context=@('Lista: membros diretos, grupo primário e grupos aninhados; uma linha lógica por associação.')
            if($r.PSObject.Properties['ModoMembros']){
                if($r.ModoMembros -in @('DIRETOS_BLOQUEIO','DIRETOS_GRUPO')){
                    $titles[4]='DN / situação'
                    $description=if($r.ModoMembros -eq 'DIRETOS_GRUPO'){'Lista: membros diretos do grupo; grupos não são expandidos.'}else{'Lista: membros diretos do bloqueio; grupos não são expandidos.'}
                    $context=@($description,('Origem: MEMBRO_DIRETO | GrupoOrigem: '+$r.GrupoOrigem),('Caminho: '+$r.Caminho))
                }else{$context=@('Lista: usuários ativos (Enabled=True); associações de cada pessoa preservadas.')}
                $fixed=@($group|Where-Object{
                    $_.Registro.Tipo -cne $r.Tipo -or $_.Registro.Origem -cne $r.Origem -or $_.Registro.GrupoOrigem -cne $r.GrupoOrigem -or $_.Registro.Caminho -cne $r.Caminho -or $_.Registro.Situacao -cne $r.Situacao
                })
                if(-not $fixed.Count){
                    $compact=$true
                    $combinedNames=-not @($group|Where-Object{$_.Registro.Nome -cne $_.Registro.Login}).Count
                    $parent=([string]$r.DN) -replace '^(?:\\.|[^,])+,',''
                    $sameParent=-not @($group|Where-Object{(($_.Registro.DN -replace '^(?:\\.|[^,])+,','') -cne $parent)}).Count
                    if($sameParent){$baseDN=ConvertTo-RelativeADPath $parent $DomainDN}
                    $context=@(('Tipo: '+$r.Tipo+' | Origem: '+$r.Origem+' | Situação: '+$r.Situacao))
                    $relation=if($r.GrupoOrigem -ceq $r.Caminho){'GrupoOrigem/Caminho: '+$r.GrupoOrigem}else{'GrupoOrigem: '+$r.GrupoOrigem+' | Caminho: '+$r.Caminho}
                    if($combinedNames){$relation+=' | Nome=Login'}
                    if($sameParent){$relation+=(' | DN=RDN + '','' + '+$baseDN)}
                    $context+=$relation
                    $lastTitle=if($sameParent){'RDN (completa o DN acima)'}else{'DN'}
                    if($combinedNames){
                        $available=$Width-10;$nameWidth=[int](($available-5)*0.5)
                        $widths=@(5,$nameWidth,($available-5-$nameWidth));$titles=@('N.','Nome / Login',$lastTitle)
                    }else{
                        $available=$Width-13;$nameWidth=[int](($available-5)*0.26);$loginWidth=[int](($available-5)*0.21)
                        $widths=@(5,$nameWidth,$loginWidth,($available-5-$nameWidth-$loginWidth));$titles=@('N.','Nome','Login',$lastTitle)
                    }
                }
            }
        }
        # Em console estreito, prioriza cabecalhos legiveis sem truncar os valores.
        if(($widths|Measure-Object -Minimum).Minimum -lt 5){throw 'CONSOLE_ESTREITO_DEMAIS'}
        $border='+'+((@($widths|ForEach-Object{'-'*($_+2)})) -join '+')+'+'
        $prefix=@(foreach($line in $context){Get-EvidenceStyledLines $line $Width})
        $prefix+=@(Get-EvidenceStyledLines $border $Width)
        $prefix+=@(ConvertTo-AuditTableRow $titles $widths 'Cyan')
        $prefix+=@(Get-EvidenceStyledLines $border $Width)
        if($Capacity-$prefix.Count -lt 1){throw 'AREA_CONSOLE_INSUFICIENTE'}
        $startsGroup=$true
        foreach($entry in $group){
            $r=$entry.Registro
            if($isAcl){
                $specific=if($r.PSObject.Properties['PermissaoEspecifica']){$r.PermissaoEspecifica}else{Get-AclScopeName @{} ([string]$r.TipoObjeto) 'Direito/propriedade'}
                $application=if($r.PSObject.Properties['Aplicacao']){$r.Aplicacao}else{Get-AclScopeName @{} ([string]$r.TipoObjetoHerdado) 'Classe descendente'}
                $permission='Direitos: '+$r.Direitos+"`n"+'Específica: '+$specific+"`n"+'Aplica-se: '+$application
                $origin=if($r.Herdada){'Herdada'}else{'Explícita'}
                $cells=if($compact){@(('{0:D4}' -f $entry.Indice),[string]$r.Direitos,('Específica: '+$specific+"`n"+'Aplica-se: '+$application))}else{@(('{0:D4}' -f $entry.Indice),$permission,[string]$r.Tipo,$origin,[string]$r.Heranca)}
            }else{
                $details='Origem: '+$r.Origem+"`n"+'GrupoOrigem: '+$r.GrupoOrigem+"`n"+'Caminho: '+$r.Caminho+"`n"+'DN: '+(ConvertTo-RelativeADPath ([string]$r.DN) $DomainDN)
                if($r.PSObject.Properties['ModoMembros'] -and $r.ModoMembros -in @('DIRETOS_BLOQUEIO','DIRETOS_GRUPO')){
                    $details='DN: '+(ConvertTo-RelativeADPath ([string]$r.DN) $DomainDN)
                }
                if($r.PSObject.Properties['Situacao']){$details+="`n"+'Situação: '+$r.Situacao}
                $cells=@(('{0:D4}' -f $entry.Indice),[string]$r.Nome,[string]$r.Login,[string]$r.Tipo,$details)
                if($compact){
                    $dn=ConvertTo-RelativeADPath ([string]$r.DN) $DomainDN
                    if($sameParent){$dn=([regex]::Match([string]$r.DN,'^(?:\\.|[^,])+')).Value}
                    $cells=if($combinedNames){@(('{0:D4}' -f $entry.Indice),[string]$r.Nome,$dn)}else{@(('{0:D4}' -f $entry.Indice),[string]$r.Nome,[string]$r.Login,$dn)}
                }
            }
            $row=@(ConvertTo-AuditTableRow $cells $widths)
            if(-not $compact){$row+=@(Get-EvidenceStyledLines $border $Width)}
            if($startsGroup){
                # Mais de um local/principal pode caber na mesma imagem.
                # Nunca deixar apenas um cabecalho no fim da pagina.
                $needed=$prefix.Count+[Math]::Min($row.Count,$Capacity-$prefix.Count)
                if($body.Count -and $body.Count+$needed -gt $Capacity){
                    Add-AuditTablePage $pages @() $body $indices
                    $body.Clear();$indices=@{}
                }
                foreach($line in $prefix){$body.Add($line)}
                $startsGroup=$false
            }elseif($body.Count+$row.Count -gt $Capacity){
                Add-AuditTablePage $pages @() $body $indices
                $body.Clear();$indices=@{}
                foreach($line in $prefix){$body.Add($line)}
            }
            # Uma linha logica muito extensa continua na proxima imagem, com
            # contexto/cabecalhos repetidos e o indice preservado nos metadados.
            for($offset=0;$offset -lt $row.Count;){
                $take=[Math]::Min($Capacity-$body.Count,$row.Count-$offset)
                for($n=0;$n -lt $take;$n++){$body.Add($row[$offset+$n])}
                $indices[$entry.Indice]=$true;$offset+=$take
                if($offset -lt $row.Count){
                    Add-AuditTablePage $pages @() $body $indices
                    $body.Clear();$indices=@{}
                    foreach($line in $prefix){$body.Add($line)}
                }
            }
        }
    }
    Add-AuditTablePage $pages @() $body $indices
    return @($pages.ToArray())
}
