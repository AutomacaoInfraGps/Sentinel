#Requires -Version 5.1
#Requires -RunAsAdministrator
[CmdletBinding(SupportsShouldProcess)]
param([Parameter(Mandatory)][string]$WindowsAccount)
$ErrorActionPreference = 'Stop'
if ($env:COMPUTERNAME -ine 'RIGEL') { throw 'Execute no Rigel.' }
$project = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
if ($project -ine 'C:\Automacao') { throw 'Use a instalacao C:\Automacao.' }
$identity = New-Object Security.Principal.NTAccount($WindowsAccount)
$sid = $identity.Translate([Security.Principal.SecurityIdentifier])
$target = Join-Path $project ('.credentials\postgresql\'+$sid.Value)
if (Test-Path -LiteralPath $target) { throw 'Pasta da conta ja existe. Confira a ACL antes de repetir a preparacao.' }
$acl = New-Object Security.AccessControl.DirectorySecurity
$acl.SetAccessRuleProtection($true, $false)
foreach ($entry in @('S-1-5-18','S-1-5-32-544')) {
    $principal = New-Object Security.Principal.SecurityIdentifier($entry)
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($principal,'FullControl','ContainerInherit,ObjectInherit','None','Allow')))
}
$acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($sid,'Modify','ContainerInherit,ObjectInherit','None','Allow')))
if ($PSCmdlet.ShouldProcess($target, 'Criar somente a pasta privada do cofre SQL desta conta')) {
    # Create intermediate directories with administrator inheritance first;
    # grant the executor Modify only on its SID directory, never on the parent.
    $parent = Split-Path -Parent $target
    foreach ($existing in @((Join-Path $project '.credentials'),$parent)) {
        if ((Test-Path -LiteralPath $existing) -and ((Get-Item -LiteralPath $existing -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Pasta de credenciais redirecionada. Confira a instalacao.'
        }
    }
    [IO.Directory]::CreateDirectory($parent) | Out-Null
    $directory = New-Object IO.DirectoryInfo($target)
    $directory.Create($acl)
    Write-Output '{"pasta_sql_da_conta_preparada":true,"cofre_backend_modificado":false,"credencial_cadastrada":false}'
}
