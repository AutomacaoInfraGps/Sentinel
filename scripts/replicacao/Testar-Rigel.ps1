$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if ($env:COMPUTERNAME -ine 'RIGEL') { throw 'Execute este pacote no Rigel.' }
$candidates = @(
    'C:\Automacao\.venv31410\Scripts\python.exe',
    'C:\Automacao\.venv\Scripts\python.exe',
    'C:\Automacao\venv\Scripts\python.exe'
)
foreach ($candidate in $candidates) {
    if (Test-Path -LiteralPath $candidate) {
        & $candidate -c "import flask; import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            & $candidate -B -m scripts.replicacao.preview_report --open
            exit $LASTEXITCODE
        }
    }
}
throw 'Python com Flask não localizado em C:\Automacao. Confira o caminho da instalação do Sentinel.'
