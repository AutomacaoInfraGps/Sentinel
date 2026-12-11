[CmdletBinding()]
param(
    [string]$ServidorAD='',
    [string]$PastaSaida='',
    [switch]$SomenteColeta,
    [string]$PythonExe='python'
)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
if(-not $PastaSaida){$PastaSaida=Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Revisao-AD-SemInterface'}
. (Join-Path $PSScriptRoot 'Coletar-PilotoAD.ps1') -ServidorAD $ServidorAD -PastaSaida $PastaSaida
$folder=Invoke-RegionalCollection -ServidorAD $ServidorAD -PastaSaida $PastaSaida -IncludeStandards $true -ExportReview $true -SemInterface $true
$source=Join-Path $folder 'Coleta-Piloto.json'
$report=Get-Content -Raw -LiteralPath $source -Encoding UTF8|ConvertFrom-Json
$events=@([ordered]@{evento='execucao';dados=$report.Execucao}|ConvertTo-Json -Depth 12 -Compress)
$events+=@($report.Controles|ForEach-Object{[ordered]@{evento='controle';Id=$_.Id;Quantidade=$_.Quantidade;ConsultaParcial=$_.ConsultaParcial;ReutilizadaDe=$_.ReutilizadaDe}|ConvertTo-Json -Compress})
$events|Set-Content -LiteralPath (Join-Path $folder 'Registro-Consulta.jsonl') -Encoding UTF8
$manifest=[ordered]@{Estado=$(if($report.Falhas.Count -or $report.Execucao.Resultado -ne 'CONSULTA_ESTRUTURADA_CONCLUIDA_NO_ESCOPO'){'COM_PENDENCIAS'}else{'COLETADO_AGUARDANDO_MONTAGEM'});Coleta='Coleta-Piloto.json';SHA256=(Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash}
$manifest|ConvertTo-Json|Set-Content -LiteralPath (Join-Path $folder 'Coleta-SemInterface.json') -Encoding UTF8
if(-not $SomenteColeta){
    $python=Get-Command $PythonExe -CommandType Application -ErrorAction SilentlyContinue|Select-Object -First 1
    if(-not $python){throw 'PYTHON_AUSENTE_DADOS_PRESERVADOS_USE_SOMENTECOLETA_OU_PYTHONEXE'}
    & $python.Source -I (Join-Path $PSScriptRoot 'Gerar-RevisaoAD-SemInterface.py') $source
    if($LASTEXITCODE -ne 0){throw 'DOCUMENTOS_COM_PENDENCIAS_CONSULTE_JSON_E_MANIFESTO'}
}
Write-Host ('Resultados: '+$folder)
if($report.Falhas.Count -or $report.Execucao.Resultado -ne 'CONSULTA_ESTRUTURADA_CONCLUIDA_NO_ESCOPO'){throw 'CONSULTA_COM_PENDENCIAS_DADOS_PRESERVADOS'}
