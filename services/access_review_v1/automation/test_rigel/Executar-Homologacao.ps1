[CmdletBinding()]
param(
    [ValidateSet('Preparar','Executar')][string]$Acao='Executar',
    [string]$Python='C:\Automacao\.venv31410\Scripts\python.exe',
    [guid]$ExecutionId=[guid]::Empty,
    [ValidateSet('Mensal')][string]$Origem='Mensal'
)
$ErrorActionPreference='Stop'
if ([IO.Path]::GetFullPath($PSScriptRoot).TrimEnd('\') -ine 'C:\testes') {
    throw 'Extraia o conteúdo do pacote em C:\testes.'
}
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw 'Python não encontrado.' }
Push-Location -LiteralPath $PSScriptRoot
try {
    if ($Acao -eq 'Preparar') {
        & $Python -B (Join-Path $PSScriptRoot 'Homologar-PA.py') prepare
        exit $LASTEXITCODE
    }
    if ($ExecutionId -eq [guid]::Empty) { throw 'ExecutionId obrigatório para executar.' }
    & $Python -B (Join-Path $PSScriptRoot 'Homologar-PA.py') check
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    # Mesma entrada mensal de produção, mas importada do pacote e com dados próprios.
    & $Python -B -m services.access_review_v1.run_monthly --inside-pad --execution-id $ExecutionId.ToString()
    $code=$LASTEXITCODE
} finally { Pop-Location }
exit $code
