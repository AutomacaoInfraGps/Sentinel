#Requires -Version 5.1
[CmdletBinding()]
param([Parameter(Mandatory)][string[]]$Server)
$ErrorActionPreference='Stop'
& (Join-Path $PSScriptRoot 'Test-AdMaintenance.ps1') -OnlyUsers -Server $Server
