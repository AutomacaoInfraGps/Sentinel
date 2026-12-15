# Shared storage boundary. No credentials, payload files or database DDL.
function Invoke-ReplicationBridge {
    param([string]$ProjectRoot, [string[]]$Arguments, [string]$InputJson)
    $python = Join-Path $ProjectRoot '.venv31410\Scripts\python.exe'
    $bridge = Join-Path $ProjectRoot 'scripts\database\publish_replication_report.py'
    if (-not (Test-Path -LiteralPath $python -PathType Leaf) -or
        -not (Test-Path -LiteralPath $bridge -PathType Leaf)) {
        throw 'Publicador SQL de replicacao ausente. Nenhuma coleta autorizada.'
    }
    $previousEncoding = $OutputEncoding
    try {
        $OutputEncoding = [Text.UTF8Encoding]::new($false)
        if ($InputJson) { $output = $InputJson | & $python -B -X utf8 $bridge @Arguments }
        else { $output = & $python -B -X utf8 $bridge @Arguments }
        if ($LASTEXITCODE -ne 0) { throw 'Publicacao SQL nao confirmada. Nao repetir sem conferencia.' }
        return (($output -join "`n") | ConvertFrom-Json)
    } finally { $OutputEncoding = $previousEncoding }
}

function Test-ReplicationSqlSelected {
    param([string]$ProjectRoot)
    return ((Test-Path -LiteralPath (Join-Path $ProjectRoot 'instance\replication-report-storage.json') -ErrorAction Stop) -or
            (Test-Path -LiteralPath (Join-Path $ProjectRoot 'instance\replication-report-sql-only.json') -ErrorAction Stop))
}

function Assert-ReplicationLegacyAllowed {
    param([string]$ProjectRoot)
    if (Test-ReplicationSqlSelected $ProjectRoot) {
        throw 'Script legado bloqueado pelo modo SQL. Nenhuma coleta ou publicacao autorizada.'
    }
}

function Start-ReplicationPublication {
    param([string]$ProjectRoot, [ValidateSet('local','publica')][string]$Source, [string]$CanonicalPath)
    if (-not (Test-ReplicationSqlSelected $ProjectRoot)) {
        return @{ Primary = $false; Receipt = $null }
    }
    $arguments = @('--prepare', '--source', $Source)
    if ($CanonicalPath) { $arguments += @('--path', $CanonicalPath) }
    $receipt = Invoke-ReplicationBridge $ProjectRoot $arguments
    if ($receipt.version -ne 1 -or $receipt.source -cne $Source -or $receipt.revision -lt 1) {
        throw 'Revisao SQL nao confirmada antes da coleta.'
    }
    return @{ Primary = $true; Receipt = $receipt }
}

function Complete-ReplicationPublication {
    param([string]$ProjectRoot, [string]$Source, $Publication, $Payload,
          [int]$RecordCount, [int]$CollectionExitCode, [string]$CanonicalPath)
    if (-not $Publication.Primary -or -not (Test-ReplicationSqlSelected $ProjectRoot) -or
        $RecordCount -le 0 -or $CollectionExitCode -ne 0) {
        throw 'Coleta/publicacao SQL nao confirmada. Nenhum arquivo legado sera gravado.'
    }
    $arguments = @('--publish', '--source', $Source)
    if ($CanonicalPath) { $arguments += @('--path', $CanonicalPath) }
    $inputJson = @{ receipt = $Publication.Receipt; payload = $Payload } | ConvertTo-Json -Depth 12 -Compress
    $result = Invoke-ReplicationBridge $ProjectRoot $arguments $inputJson
    if ($result.publicacao_sql_confirmada -ne $true) { throw 'Commit SQL nao confirmado.' }
    Write-Host 'Relatorio de replicacao publicado no SQL. Nenhum JSON/HTML operacional gravado.'
}
