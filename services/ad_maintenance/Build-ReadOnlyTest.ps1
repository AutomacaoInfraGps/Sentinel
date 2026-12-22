#Requires -Version 5.1
[CmdletBinding()]
param([Parameter(Mandatory)][string]$Destination)
$ErrorActionPreference = 'Stop'
$modulePath = Join-Path $PSScriptRoot 'AdMaintenance.psm1'
$sourcePath = Join-Path $PSScriptRoot 'Test-AdMaintenance.ps1'
$tokens=$null; $parseErrors=$null
$moduleAst = [Management.Automation.Language.Parser]::ParseFile($modulePath,[ref]$tokens,[ref]$parseErrors)
if ($parseErrors.Count) { throw 'Modulo invalido.' }
$functions = @($moduleAst.FindAll({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst]},$true) |
    Where-Object Name -ne 'Write-MaintenanceEvent' | ForEach-Object { $_.Extent.Text }) -join "`r`n`r`n"
$source = [IO.File]::ReadAllText($sourcePath)
$import = "Import-Module (Join-Path `$PSScriptRoot 'AdMaintenance.psm1') -Force"
if (-not $source.Contains($import)) { throw 'Ponto de composicao nao encontrado.' }
$standalone = $source.Replace($import,$functions).Replace('Test-AdMaintenance.ps1','Testar-ProjetoAD.ps1')
$null = [Management.Automation.Language.Parser]::ParseInput($standalone,[ref]$tokens,[ref]$parseErrors)
if ($parseErrors.Count) { throw 'Script autonomo invalido.' }
$parent = Split-Path ([IO.Path]::GetFullPath($Destination))
if (-not (Test-Path -LiteralPath $parent)) { $null=New-Item -ItemType Directory -Path $parent -Force }
[IO.File]::WriteAllText([IO.Path]::GetFullPath($Destination),$standalone,(New-Object Text.UTF8Encoding($true)))
Write-Output "Script completo gerado em: $Destination"
