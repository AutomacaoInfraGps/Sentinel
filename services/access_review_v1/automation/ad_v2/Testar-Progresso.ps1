$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Coletar-PilotoAD.ps1')
function Assert($Condition,[string]$Message){if(-not $Condition){throw $Message}}
$previousHome=$env:SENTINEL_ACCESS_REVIEW_HOME
$previousProgress=$env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE
$root=Join-Path ([IO.Path]::GetTempPath()) ('AD-PROGRESS-TEST-'+[guid]::NewGuid().ToString('N'))
$runtime=Join-Path $root 'runtime'
$null=New-Item -ItemType Directory -Path $runtime
$events=Join-Path $runtime 'test.events.jsonl'
$outside=Join-Path $root 'outside.events.jsonl'
try{
    $env:SENTINEL_ACCESS_REVIEW_HOME=$root
    $env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE=Join-Path $runtime 'test.json'
    Write-ReviewStep 'AD_LOCAL_SERVER' "SRV01`nSANITIZADO" -Current 2 -Total 42
    try{throw 'SECRET_NEVER_SERIALIZE'}catch{Write-ReviewStep 'AD_LOCAL_SERVER' 'SRV01' 'warning' -Failure $_}
    Write-ReviewStep 'AD_CAPTURE' 'controle-1' 'completed' -Current 1 -Total 332
    $raw=Get-Content -LiteralPath $events -Raw -Encoding UTF8
    $lines=@(Get-Content -LiteralPath $events -Encoding UTF8|ForEach-Object{$_|ConvertFrom-Json})
    Assert ($lines.Count -eq 3) 'Eventos ausentes ou duplicados'
    Assert ($lines[0].code -eq 'AD_LOCAL_SERVER' -and $lines[0].current -eq 2 -and $lines[0].total -eq 42) 'Etapa perdeu contador'
    Assert ($lines[0].target -eq 'SRV01 SANITIZADO') 'Alvo com controle de linha'
    Assert ($lines[1].error_type -eq 'RuntimeException') 'Tipo técnico de falha ausente'
    Assert (-not $raw.Contains('SECRET_NEVER_SERIALIZE')) 'Texto bruto da exceção exposto'
    Assert ($lines[2].status -eq 'completed') 'Conclusão perdida'
    $folder='C:\Projeto\instance\access_review\dados\documentos\RevisoesManuais\550e8400-e29b-41d4-a716-446655440000\_coleta\dados\execucoes\ServidoresWindows\AD-V2\20260101-060000-1234abcd\evidencias'
    $prefix='G-S-1-5-21-1111111111-2222222222-3333333333-44444-diretos-membros'
    $short=Get-EvidenceImagePath $folder $prefix 1
    Assert ($short.Length -le 240) 'Caminho longo nao foi encurtado'
    Assert ((Split-Path $short -Parent) -eq $folder) 'Nome curto alterou a pasta da revisao'
    Assert ($short -eq (Get-EvidenceImagePath $folder $prefix 1)) 'Nome curto nao e deterministico'
    Assert ($short -ne (Get-EvidenceImagePath $folder ($prefix+'-outro') 1)) 'Controles diferentes colidiram'
    Assert ($short -ne (Get-EvidenceImagePath $folder $prefix 2)) 'Paginas diferentes colidiram'
    Assert ((Split-Path (Get-EvidenceImagePath $root 'DomainAdmins-membros' 1) -Leaf) -eq 'DomainAdmins-membros-001.png') 'Nome curto existente foi alterado'
    $pathFailure=$null
    try{Get-EvidenceImagePath ($folder+('\subpasta'*20)) $prefix 1}catch{$pathFailure=Get-SafeError $_}
    Assert ($pathFailure -eq 'CAPTURE_PATH_TOO_LONG') 'Pasta excessiva perdeu codigo de erro'
    $inner=[IO.PathTooLongException]::new('SECRET_NEVER_SERIALIZE')
    $wrapper=[Management.Automation.MethodInvocationException]::new('SECRET_WRAPPER',$inner)
    $record=[Management.Automation.ErrorRecord]::new($wrapper,'Synthetic',[Management.Automation.ErrorCategory]::WriteError,$null)
    Assert ((Get-SafeError $record) -eq 'CAPTURE_PATH_TOO_LONG') 'Erro interno nao foi classificado'
    $details=Get-EvidenceFailureDetails $record
    Assert ($details.inner_type -eq 'PathTooLongException') 'Excecao interna ausente'
    $wrapper.Data['EvidenceOperation']='SAVE_PNG'
    $wrapper.Data['EvidencePathLength']=263
    Write-ReviewStep 'AD_CAPTURE' 'controle-2' 'warning' -Failure $record
    $raw=Get-Content -LiteralPath $events -Raw -Encoding UTF8
    Assert (-not $raw.Contains('SECRET_')) 'Diagnostico expos mensagem bruta'
    $last=(Get-Content -LiteralPath $events -Encoding UTF8|Select-Object -Last 1)|ConvertFrom-Json
    Assert ($last.path_length -eq 263 -and $last.operation -eq 'SAVE_PNG') 'Operacao e comprimento nao publicados'
    & {
        $fixture=Join-Path $runtime 'synthetic-image.fixture'
        try{
            Set-Content -LiteralPath $fixture -Value 'Teste sintetico; nao e uma captura de tela.' -Encoding UTF8
            function Save-EvidenceWithRetry {return 1}
            $script:ReviewCaptureExpected=4;$script:ReviewCaptureDone=0
            $images=[Collections.Generic.List[object]]::new()
            Add-EvidencePageCapture $null $fixture ([pscustomobject]@{Inicio=1;Fim=1}) $images
            $frames=@(Get-Content -LiteralPath $events -Encoding UTF8|ForEach-Object{$_|ConvertFrom-Json}|Where-Object{$_.PSObject.Properties['code'] -and $_.code -eq 'AD_CAPTURE_PROGRESS'})
            Assert ($frames.Count -eq 1 -and $frames[0].current -eq 1 -and $frames[0].total -eq 4) 'Imagem salva nao publicou contagem'
            function Save-EvidenceWithRetry {throw 'SYNTHETIC_CAPTURE_FAILURE'}
            try{Add-EvidencePageCapture $null $fixture ([pscustomobject]@{Inicio=1;Fim=1}) $images}catch{}
            Assert ($script:ReviewCaptureDone -eq 1) 'Falha de captura avancou o contador'
        }finally{
            Remove-Item -LiteralPath $fixture -Force
            Remove-Variable -Name ReviewCaptureExpected,ReviewCaptureDone -Scope Script -ErrorAction SilentlyContinue
        }
    }
    $env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE=Join-Path $root 'outside.json'
    Write-ReviewStep 'AD_DOMAIN'
    Assert (-not (Test-Path -LiteralPath $outside)) 'Evento gravado fora do runtime'
    Write-Output 'OK: etapas, contadores, falhas internas sanitizadas, nomes curtos e limite de diretorio; sem AD/rede/desktop.'
}finally{
    $env:SENTINEL_ACCESS_REVIEW_HOME=$previousHome
    $env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE=$previousProgress
    if(Test-Path -LiteralPath $events){Remove-Item -LiteralPath $events -Force}
    if(Test-Path -LiteralPath $outside){Remove-Item -LiteralPath $outside -Force}
    Remove-Item -LiteralPath $runtime -Force
    Remove-Item -LiteralPath $root -Force
}
