[CmdletBinding()]
param([switch]$SomenteMontagem,[ValidateSet('evidencias','xlsx','ambos')][string]$SaidaAD='ambos')
$ErrorActionPreference='Stop'
$root=$env:SENTINEL_ACCESS_REVIEW_HOME
$python=$env:SENTINEL_ACCESS_REVIEW_PYTHON
$bridge=Join-Path $PSScriptRoot '..\ad_v2.py'
$output=Join-Path $root 'dados\execucoes\ServidoresWindows'
if($SomenteMontagem){
    $coleta=& $python -B $bridge locate $root
    if($LASTEXITCODE -ne 0){throw 'Coleta AD V2 preservada nao localizada.'}
}else{
    Set-ReviewProgress -Stage 'windows_capture' -Percent 12
    $package=Join-Path $PSScriptRoot 'ad_v2'
    $runs=Join-Path $output 'AD-V2'
    . (Join-Path $package 'Coletar-PilotoAD.ps1') -PastaSaida $runs
    $filterServers=[bool]$env:SENTINEL_ACCESS_REVIEW_SERVERS
    $selectedServers=@()
    if($filterServers){
        # No Windows PowerShell 5.1, @(... | ConvertFrom-Json) pode aninhar o array.
        # Enumere os nomes antes de vincular ao parametro string[] do coletor.
        $decodedServers=$env:SENTINEL_ACCESS_REVIEW_SERVERS|ConvertFrom-Json
        $selectedServers=@($decodedServers|ForEach-Object{$_})
    }
    $folder=Invoke-RegionalCollection '' $runs ($SaidaAD -eq 'xlsx') $true $true 'Automatico' $SaidaAD -FiltrarServidores $filterServers -ServidoresLocais $selectedServers
    $coleta=Join-Path $folder 'Coleta-Piloto.json'
}
Set-ReviewProgress -Stage 'collected' -Percent 78
if($env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE){
    Set-Content -LiteralPath ($env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE+'.collected') -Value 'OK' -Encoding ASCII
}
Set-ReviewProgress -Stage 'assembling' -Percent 84
& $python -B $bridge publish $root $coleta --saida $(if($SomenteMontagem){'auto'}else{$SaidaAD})
if($LASTEXITCODE -eq 2){
    Set-ReviewProgress -Stage 'windows_v2_partial' -Percent 96
    exit 2
}
if($LASTEXITCODE -ne 0){throw 'Falha ao montar os documentos AD V2.'}
Set-ReviewProgress -Stage 'assembled' -Percent 96
