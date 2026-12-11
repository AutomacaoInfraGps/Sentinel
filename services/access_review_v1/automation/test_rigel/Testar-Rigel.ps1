[CmdletBinding()]
param(
    [ValidateSet('Verificar','Cofre','Diagnostico','Mouse','Coleta','Completo')][string]$Acao='Verificar',
    [string]$Python='C:\Automacao\.venv\Scripts\python.exe',
    [switch]$MoverMouse
)
$ErrorActionPreference='Stop'
try {
    $base=[IO.Path]::GetFullPath($PSScriptRoot)
    if(-not (Test-Path -LiteralPath $Python -PathType Leaf)){throw 'PYTHON_NAO_ENCONTRADO'}
    $manifest=Get-Content -LiteralPath (Join-Path $base 'Manifesto-Pacote.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    if($manifest.kind -ne 'sentinel-rigel-precommit-test'){throw 'PACOTE_TESTE_INVALIDO'}
    foreach($entry in $manifest.files.PSObject.Properties){
        $path=[IO.Path]::GetFullPath((Join-Path $base $entry.Name))
        if(-not $path.StartsWith($base+[IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)){throw 'CAMINHO_PACOTE_INVALIDO'}
        if(-not (Test-Path -LiteralPath $path -PathType Leaf)){throw 'ARQUIVO_PACOTE_AUSENTE'}
        if((Get-Item -LiteralPath $path).Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'LINK_NO_PACOTE'}
        if((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ine $entry.Value){throw 'HASH_PACOTE_DIVERGENTE'}
    }
    Push-Location -LiteralPath $base
    try {
        $arguments=@('-B',(Join-Path $base 'Testar-Rigel.py'),$Acao.ToLowerInvariant())
        if($MoverMouse){$arguments+='--move-mouse'}
        & $Python @arguments
        $code=$LASTEXITCODE
    }finally{Pop-Location}
    exit $code
}catch{
    Write-Host ('[TEST_SETUP_FAILED] '+$_.Exception.Message) -ForegroundColor Red
    Write-Host 'Confira o caminho do Python e a integridade do pacote. Nenhuma politica foi alterada.'
    exit 1
}
