<# Coleta de leitura. Nao inicia worker, nao importa configuracoes/segredos e nao envia mensagens. #>
[CmdletBinding()]
param(
    [string]$AccountScope = 'C:\AlertAD-Test\contas-escopo\contas-escopo.json',
    [string]$Database = 'C:\ProgramData\Sentinel\AlertAD\data\alertad.db',
    [string]$PythonPath = 'C:\Automacao\services\alertad_v1\.venv\Scripts\python.exe',
    [string]$OutputDirectory = 'C:\AlertAD-Test\coletas',
    [ValidateRange(1,168)][int]$Hours = 24,
    [ValidateRange(1,200000)][int]$MaxRecords = 50000
)
$ErrorActionPreference = 'Stop'
foreach ($item in @($AccountScope, $Database, $PythonPath, (Join-Path $PSScriptRoot 'export_alertad_capture.py'))) {
    if (-not (Test-Path -LiteralPath $item -PathType Leaf)) { throw 'Arquivo obrigatorio ausente. Confira os caminhos dos parametros e mantenha o exportador junto ao PS1.' }
}
& $PythonPath -B (Join-Path $PSScriptRoot 'export_alertad_capture.py') --database $Database --check
if ($LASTEXITCODE -ne 0) { throw 'Pre-validacao SQLite falhou. Confira o codigo acima; a consulta AD nao foi iniciada.' }
$scope = Get-Content -LiteralPath $AccountScope -Raw -Encoding UTF8 | ConvertFrom-Json
if ($scope.assinatura -ne 'AlertAD-Autenticacoes') { throw 'Inventario de outra assinatura.' }
$accounts = @($scope.contas | Where-Object { $_.Enabled -eq $true } | Sort-Object SID -Unique)
if ($accounts.Count -eq 0 -or $accounts.Count -gt 10000) { throw 'Inventario vazio ou acima do limite de 10000 contas.' }
Import-Module ActiveDirectory -ErrorAction Stop
$server = (Get-ADDomain -ErrorAction Stop).PDCEmulator
if (-not $server) { throw 'Nao foi possivel identificar o PDC para a leitura.' }
$results = @()
$index = 0
foreach ($account in $accounts) {
    $index++
    if ([string]$account.SID -notmatch '^S-1-5-21-(\d+-){2}\d+-\d+$') { throw 'SID invalido no inventario.' }
    $record = [ordered]@{ sid=[string]$account.SID; enabled=$true; status='unavailable' }
    try {
        $user = Get-ADUser -Identity ([string]$account.SID) -Server $server -Properties pwdLastSet,PasswordNeverExpires,msDS-UserPasswordExpiryTimeComputed,LockedOut,lockoutTime -ErrorAction Stop
        $raw = $user.'msDS-UserPasswordExpiryTimeComputed'
        if ($null -eq $raw) { throw 'Computed expiry unavailable' }
        $never = [bool]$user.PasswordNeverExpires -or ([Int64]$raw -eq [Int64]::MaxValue)
        $change = ([Int64]$user.pwdLastSet -eq 0)
        $expiry = $null
        $lastSet = $null
        $lockedAt = $null
        if (-not $never -and -not $change) {
            if ([Int64]$raw -le 0) { throw 'Invalid computed expiry' }
            $expiry = [DateTime]::FromFileTimeUtc([Int64]$raw).ToString('o')
        }
        if ([Int64]$user.pwdLastSet -gt 0) { $lastSet = [DateTime]::FromFileTimeUtc([Int64]$user.pwdLastSet).ToString('o') }
        if ([Int64]$user.lockoutTime -gt 0) { $lockedAt = [DateTime]::FromFileTimeUtc([Int64]$user.lockoutTime).ToString('o') }
        $record.enabled = [bool]$user.Enabled
        $record.status = 'ok'
        $record.expires_at_utc = $expiry
        $record.password_last_set_utc = $lastSet
        $record.never_expires = $never
        $record.must_change = $change
        $record.locked_out = [bool]$user.LockedOut
        $record.locked_at_utc = $lockedAt
    } catch {
        Write-Warning ('Consulta AD indisponivel para a conta de indice {0}; motivo omitido da exportacao.' -f $index)
    }
    $record.checked_at_utc = [DateTime]::UtcNow.ToString('o')
    $results += [PSCustomObject]$record
}
$destination = [IO.Path]::GetFullPath($OutputDirectory)
$runName = 'AlertAD-captura-' + [DateTime]::UtcNow.ToString('yyyyMMdd-HHmmss') + '-' + [Guid]::NewGuid().ToString('N').Substring(0,8)
$runDirectory = Join-Path $destination $runName
New-Item -ItemType Directory -Path $runDirectory -ErrorAction Stop | Out-Null
$jsonPath = Join-Path $runDirectory 'capture.json'
$payload = @{ accounts=@($results); captured_at_utc=[DateTime]::UtcNow.ToString('o') }
$previousEncoding = $OutputEncoding
try {
    $OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $payload | ConvertTo-Json -Depth 6 -Compress | & $PythonPath -B (Join-Path $PSScriptRoot 'export_alertad_capture.py') --database $Database --output $jsonPath --hours $Hours --max-records $MaxRecords
    if ($LASTEXITCODE -ne 0) { throw 'Exportacao interrompida. Nenhum pacote foi gerado.' }
} finally { $OutputEncoding = $previousEncoding }
$archive = Join-Path $destination ($runName + '.zip')
Compress-Archive -LiteralPath $jsonPath -DestinationPath $archive -ErrorAction Stop
$hash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash
[IO.File]::WriteAllText(($archive + '.sha256'), $hash + '  ' + [IO.Path]::GetFileName($archive), (New-Object System.Text.UTF8Encoding($false)))
Write-Output ('Captura anonimizada: ' + $archive)
Write-Output ('SHA256: ' + $hash)
