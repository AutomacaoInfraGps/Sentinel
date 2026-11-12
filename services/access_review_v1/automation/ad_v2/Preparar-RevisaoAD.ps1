[CmdletBinding()]
param(
    [string]$ServidorAD='',
    [string]$PastaSaida='',
    [switch]$SomenteConsulta,
    [switch]$SomenteColeta,
    [ValidateSet('Automatico','Manual','Mensal')][string]$ModoExecucao='Automatico',
    [string]$ColetaExistente=''
)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
$startupLog=$null
$startupStage='PREPARACAO_LOG'
try{
    $startupRoot=if($PastaSaida){[IO.Path]::GetFullPath($PastaSaida)}else{Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Piloto-AD-V2'}
    $startupDirectory=Join-Path $startupRoot 'inicializacao'
    $null=New-Item -ItemType Directory -Path $startupDirectory -Force
    $startupLog=Join-Path $startupDirectory ((Get-Date -Format 'yyyyMMdd-HHmmss')+'-'+[guid]::NewGuid().ToString('N').Substring(0,8)+'.log')
    @('Classificacao: RESTRITA','Versao: piloto-1.39',('Inicio: '+(Get-Date).ToString('o')),'Etapa: INICIALIZACAO')|Set-Content -LiteralPath $startupLog -Encoding UTF8
    Write-Host ('Log de inicializacao: '+$startupLog)
    $startupStage='VALIDACAO_PARAMETROS'
    if($SomenteColeta -and ($ColetaExistente -or $SomenteConsulta)){throw 'SOMENTE_COLETA_REQUER_DADOS_E_CAPTURAS_NOVAS'}
    $startupStage='CARREGAMENTO_DO_PACOTE'
    . (Join-Path $PSScriptRoot 'Coletar-PilotoAD.ps1') -ServidorAD $ServidorAD -PastaSaida $PastaSaida
    Add-Content -LiteralPath $startupLog -Value 'Etapa: PACOTE_CARREGADO' -Encoding UTF8
    if($ColetaExistente){
        if($ServidorAD -or $SomenteConsulta){throw 'MONTAGEM_EXISTENTE_NAO_REQUER_SERVIDOR_OU_CONSULTA'}
        $coleta=(Resolve-Path -LiteralPath $ColetaExistente -ErrorAction Stop).Path
    }else{
        $startupStage='COLETA_AD_E_CAPTURAS'
        $folder=Invoke-RegionalCollection $ServidorAD $PastaSaida ([bool]$SomenteConsulta) $true $true $ModoExecucao
        $coleta=Join-Path $folder 'Coleta-Piloto.json'
    }
    Add-Content -LiteralPath $startupLog -Value ('Coleta: '+$coleta) -Encoding UTF8
    if($SomenteColeta){
        Add-Content -LiteralPath (Join-Path $folder 'Resumo.txt') -Value @('Modo: SOMENTE_COLETA','Montagem: ADIADA_PARA_MAQUINA_LOCAL') -Encoding UTF8
        Write-Host 'Coleta finalizada. Copie a pasta completa de resultados para montar DOCX e Excel localmente.' -ForegroundColor Green
        Write-Host ('Pasta: '+$folder)
        Add-Content -LiteralPath $startupLog -Value 'Etapa: SOMENTE_COLETA_FINALIZADA; montagem adiada para maquina local.' -Encoding UTF8
        return
    }
    $startupStage='MONTAGEM_LOCAL'
    Invoke-ReviewGeneration $coleta
    Add-Content -LiteralPath $startupLog -Value 'Etapa: MONTAGEM_ENCERRADA; confira o manifesto dos documentos.' -Encoding UTF8
}catch{
    if($_.Exception.Message -in @('EXECUCAO_MENSAL_REQUER_CONTA_BOT_CONFIGURADA','CONTA_BOT_NAO_CONFIGURADA','CONTA_BOT_CONFIGURADA_INVALIDA')){
        $message='Configure SENTINEL_AD_BOT_ACCOUNT no formato DOMINIO\conta e execute o modo mensal com essa identidade Windows real. A autoria nao sera substituida artificialmente.'
    }elseif($_.Exception.Message -eq 'SOMENTE_COLETA_REQUER_DADOS_E_CAPTURAS_NOVAS'){
        $message='Use -SomenteColeta sozinho para consultar dados e tirar prints. Nao combine com -SomenteConsulta ou -ColetaExistente.'
    }else{$message='Nao foi possivel concluir esta etapa. Confira o log de inicializacao e os resultados da execucao. Nenhuma mensagem bruta foi exportada.'}
    $errorType=$_.Exception.GetType().Name
    $code=if($errorType -match 'Security'){'BLOQUEIO_DE_SEGURANCA_OU_POLITICA'}elseif($errorType -match 'ParameterBinding'){'PARAMETRO_INVALIDO_OU_PACOTE_DESATUALIZADO'}elseif($errorType -match 'CommandNotFound|ItemNotFound'){'ARQUIVO_OU_COMANDO_NAO_LOCALIZADO'}else{$errorType}
    if($startupLog){
        try{Add-Content -LiteralPath $startupLog -Value @(('Etapa com falha: '+$startupStage),('Codigo: '+$code),('Mensagem: '+$message)) -Encoding UTF8}catch{}
    }
    Write-Host $message -ForegroundColor Red
    if($startupLog){Write-Host ('Log: '+$startupLog) -ForegroundColor Yellow}
    # Excecao preserva codigo de falha; -NoExit do iniciador mantem a tela visivel.
    throw [InvalidOperationException]::new($message)
}
