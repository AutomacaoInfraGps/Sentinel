#Requires -Version 5.1
[CmdletBinding(SupportsShouldProcess)]
param([Parameter(Mandatory)][string]$StatePath, [Parameter(Mandatory)][string]$ServiceAccount)
$ErrorActionPreference = 'Stop'
if (-not [IO.Path]::IsPathRooted($StatePath)) { throw 'Use caminho absoluto privado fora do diretorio estatico.' }
if (Test-Path -LiteralPath $StatePath) { throw 'O diretorio ja existe; confira suas permissoes manualmente.' }
$identity = New-Object Security.Principal.NTAccount($ServiceAccount)
$sid = $identity.Translate([Security.Principal.SecurityIdentifier])
$acl = New-Object Security.AccessControl.DirectorySecurity
$acl.SetAccessRuleProtection($true, $false)
foreach ($entry in @('S-1-5-18', 'S-1-5-32-544', $sid.Value)) {
    $target = New-Object Security.Principal.SecurityIdentifier($entry)
    $rule = New-Object Security.AccessControl.FileSystemAccessRule($target, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
    $acl.AddAccessRule($rule)
}
if ($PSCmdlet.ShouldProcess($StatePath, 'Criar estado privado para gMSA, SYSTEM e administradores')) {
    $directory = New-Object IO.DirectoryInfo($StatePath)
    $directory.Create($acl)
}
