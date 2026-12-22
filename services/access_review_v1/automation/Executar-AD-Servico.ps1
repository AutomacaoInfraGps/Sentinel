[CmdletBinding()]
param([Parameter(Mandatory)][string]$Contexto,[ValidateSet('evidencias','xlsx','ambos')][string]$SaidaAD='ambos')
$ErrorActionPreference='Stop'
$validatedRoot=$null
$phase='CONTEXTO_EXECUTOR'
try{
    $data=Get-Content -LiteralPath $Contexto -Raw -Encoding UTF8|ConvertFrom-Json
    $identity=[Security.Principal.WindowsIdentity]::GetCurrent().Name
    $sha=[Security.Cryptography.SHA256]::Create()
    try{$hash=[BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($identity.ToLowerInvariant()))).Replace('-','').ToLowerInvariant()}finally{$sha.Dispose()}
    if($hash -ne $data.identity_hash){throw 'IDENTIDADE_EXECUTOR_INVALIDA'}
    $allowed=@('SENTINEL_ACCESS_REVIEW_HOME','SENTINEL_ACCESS_REVIEW_CODE','SENTINEL_ACCESS_REVIEW_PYTHON','SENTINEL_ACCESS_REVIEW_PROGRESS_FILE','SENTINEL_ACCESS_REVIEW_TRIGGER','SENTINEL_ACCESS_REVIEW_REQUESTER','SENTINEL_AD_LOCAL_GPO_ID','SENTINEL_ACCESS_REVIEW_SERVERS')
    foreach($name in $allowed | Where-Object {$_ -notin @('SENTINEL_AD_LOCAL_GPO_ID','SENTINEL_ACCESS_REVIEW_SERVERS')}){
        if($null -eq $data.env.PSObject.Properties[$name]){throw 'CONTEXTO_EXECUTOR_INCOMPLETO'}
    }
    if([IO.Path]::GetFullPath($data.env.SENTINEL_ACCESS_REVIEW_CODE).TrimEnd('\') -ine [IO.Path]::GetFullPath($PSScriptRoot).TrimEnd('\')){throw 'CODIGO_EXECUTOR_INVALIDO'}
    if($data.env.SENTINEL_ACCESS_REVIEW_TRIGGER -notin @('manual','monthly')){throw 'ACIONAMENTO_EXECUTOR_INVALIDO'}
    foreach($field in $data.env.PSObject.Properties){
        if($field.Name -notin $allowed -or $field.Value -isnot [string]){throw 'CONTEXTO_EXECUTOR_INVALIDO'}
        [Environment]::SetEnvironmentVariable($field.Name,$field.Value,'Process')
    }
    $env:SENTINEL_AD_BOT_ACCOUNT=$identity
    $env:PYTHONUTF8='1';$env:PYTHONIOENCODING='utf-8'
    $validatedRoot=$env:SENTINEL_ACCESS_REVIEW_HOME
    $phase='INICIALIZACAO_COLETOR_AD'
    & (Join-Path $PSScriptRoot 'execute.ps1') -Area windows -SaidaAD $SaidaAD
    exit $LASTEXITCODE
}catch{
    $failure=$_
    $type=$failure.Exception.GetType().FullName
    $code='COLLECTOR_START_FAILED'
    if($type -match 'ItemNotFound|FileNotFound|DirectoryNotFound' -or $failure.FullyQualifiedErrorId -match 'PathNotFound'){$code='INPUT_FILE_MISSING'}
    elseif($type -match 'Unauthorized|Security'){$code='ACCESS_DENIED'}
    if($validatedRoot){
        try{
            $output=Join-Path $validatedRoot 'dados\execucoes\ServidoresWindows'
            New-Item -ItemType Directory -Path $output -Force|Out-Null
            # Não exporta mensagem bruta, variáveis locais, argumentos nem credenciais.
            [ordered]@{Etapa=$phase;Codigo=$code;TipoExcecao=$type;IdErro=$failure.FullyQualifiedErrorId;
                Script=$failure.InvocationInfo.ScriptName;Linha=$failure.InvocationInfo.ScriptLineNumber;
                RegistradoEm=(Get-Date).ToString('o')}|ConvertTo-Json|Set-Content -LiteralPath (Join-Path $output 'Falha-Executor-AD.json') -Encoding UTF8
        }catch{}
    }
    Write-Host ('Codigo: '+$code) -ForegroundColor Red
    Write-Host 'A execução AD não pôde ser concluída. Confira o contexto, o perfil e as permissões da conta técnica.' -ForegroundColor Red
    exit 1
}
