[CmdletBinding()]
param([Parameter(Mandatory)][string]$DominioDn,[Parameter(Mandatory)][string]$DominioDNS)
$ErrorActionPreference='Stop'
Import-Module ActiveDirectory
$roots=@(('OU=Domain Controllers,'+$DominioDn),('OU=Servidores,OU=Galaxia,'+$DominioDn))
$byDn=@{}
$properties=@('OperatingSystem','Description','CanonicalName','primaryGroupID')
foreach($root in $roots){
 $null=Get-ADOrganizationalUnit -Identity $root -ErrorAction Stop
 foreach($computer in @(Get-ADComputer -SearchBase $root -SearchScope Subtree -Filter * -Properties $properties)){
  $byDn[$computer.DistinguishedName]=$computer
 }
}
$records=@($byDn.Values|Sort-Object DistinguishedName|ForEach-Object {
 [pscustomobject]@{Nome=$_.Name;DN=$_.DistinguishedName;Descricao=$_.Description;SistemaOperacional=$_.OperatingSystem;ControladorDominio=($_.primaryGroupID -in @(516,521))}
})
$containers=@{}
foreach($root in $roots){$containers[$root]=[System.Collections.Generic.List[string]]::new()}
foreach($computer in $records){
 $parent=$computer.DN -replace '^(?:\\.|[^,])+,',''
 if(-not $containers.ContainsKey($parent)){$containers[$parent]=[System.Collections.Generic.List[string]]::new()}
 $containers[$parent].Add($computer.Nome)
}
$views=@(foreach($dn in ($containers.Keys|Sort-Object)){
 $item=Get-ADObject -Identity $dn -Properties CanonicalName -ErrorAction Stop
 $inside=@($roots|Where-Object {$dn -eq $_ -or $dn.EndsWith(','+$_,[System.StringComparison]::OrdinalIgnoreCase)}).Count -gt 0
 [pscustomobject]@{DN=$dn;Nome=$item.Name;Caminho=$item.CanonicalName;PastaServidores=$inside;Servidores=@($containers[$dn]|Sort-Object -Unique)}
})
[pscustomobject]@{Criterio='Somente computadores nas arvores Domain Controllers e Galaxia/Servidores';Raizes=$roots;Servidores=$records;Containers=$views}
