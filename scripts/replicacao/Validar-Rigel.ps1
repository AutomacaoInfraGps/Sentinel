[CmdletBinding()]
param([string]$PythonPath)

$ErrorActionPreference = 'Stop'
if ($env:COMPUTERNAME -ine 'RIGEL') { throw 'Execute a bateria no Rigel.' }
if (-not $PythonPath) {
    $PythonPath = @(
        'C:\Automacao\.venv31410\Scripts\python.exe',
        'C:\Automacao\.venv\Scripts\python.exe',
        'C:\Automacao\venv\Scripts\python.exe'
    ) | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
}
if (-not $PythonPath -or -not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) {
    throw 'Informe o Python do Sentinel no parametro -PythonPath.'
}
Push-Location -LiteralPath $PSScriptRoot
try {
    & $PythonPath -B -m scripts.replicacao.validate_rigel
    exit $LASTEXITCODE
}
finally { Pop-Location }
