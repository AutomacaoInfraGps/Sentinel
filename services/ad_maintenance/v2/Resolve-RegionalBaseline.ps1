#Requires -Version 5.1
[CmdletBinding(SupportsShouldProcess,ConfirmImpact='High')]
param(
    [Parameter(Mandatory)][string]$StatePath,
    [string]$RequestId,
    [int]$OptionId,
    [guid]$GroupGuid,
    [string]$RegionalDN,
    [string]$Reason,
    [switch]$Revoke,
    [string]$Server,
    [ValidatePattern('^[A-Z]{3}$')][string]$Prefix
)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
Import-Module (Join-Path $PSScriptRoot '..\AdMaintenance.psm1')
Import-Module (Join-Path $PSScriptRoot 'RegionalBaseline.psm1') -Force
$state=(Resolve-Path -LiteralPath $StatePath -ErrorAction Stop).Path
$lock=[IO.File]::Open((Join-Path $state 'execution.lock'),'OpenOrCreate','ReadWrite','None')
try {
    $snapshot=Get-Content -LiteralPath (Join-Path $state 'baseline-regionais.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not $RequestId -and -not $Revoke) {
        if ($OptionId -or $GroupGuid -ne [guid]::Empty -or $RegionalDN) { throw 'Informe RequestId.' }
        $snapshot.Requests | ConvertTo-Json -Depth 8
        return
    }
    $identity=[Security.Principal.WindowsIdentity]::GetCurrent()
    $principal=New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Execute com uma conta administrativa em sessao elevada.' }
    if ([string]::IsNullOrWhiteSpace($Reason) -or $Reason.Length -gt 500) { throw 'Informe motivo de 1 a 500 caracteres.' }
    if ($Revoke) {
        if ($RequestId -or $OptionId -or $GroupGuid -ne [guid]::Empty -or $RegionalDN -or -not $Server -or -not $Prefix) {
            throw 'Revogacao exige apenas Server, Prefix e Reason.'
        }
        $known=@(Read-RegionalDecisions $state | Where-Object { $_.Server -ieq $Server -and $_.Prefix -ieq $Prefix })
        if ($known.Count -eq 0) { throw 'Nenhuma decisao encontrada para revogar.' }
        $target=[pscustomobject]@{GroupGuid=''; RegionalDN=''}
    } else {
        if ($Server -or $Prefix) { throw 'Server e Prefix sao derivados da pendencia.' }
        $age=[datetimeoffset]::UtcNow-[datetimeoffset]::Parse($snapshot.CollectedAtUtc)
        if ($age.TotalHours -gt 24 -or $age.TotalSeconds -lt 0) { throw 'Baseline antiga ou futura: execute uma coleta completa antes de decidir.' }
        $requests=@($snapshot.Requests | Where-Object Id -eq $RequestId)
        if ($requests.Count -ne 1) { throw 'Pendencia inexistente; consulte a baseline atual.' }
        $request=$requests[0]; $Server=$request.Server; $Prefix=$request.Prefix
        if ($OptionId -gt 0 -and $GroupGuid -eq [guid]::Empty -and -not $RegionalDN) {
            $options=@($request.Options | Where-Object OptionId -eq $OptionId)
            if ($options.Count -ne 1) { throw 'Opcao inexistente.' }
            $target=$options[0]
        } elseif ($OptionId -eq 0 -and $GroupGuid -ne [guid]::Empty -and $RegionalDN) {
            $target=[pscustomobject]@{GroupGuid=[string]$GroupGuid; RegionalDN=$RegionalDN}
        } else { throw 'Escolha OptionId OU informe GroupGuid e RegionalDN para outro destino.' }
        Import-Module ActiveDirectory -ErrorAction Stop
        $root=Get-ADRootDSE -Server $Server -ErrorAction Stop
        $structure=Get-RegionalStructure $Server $root.defaultNamingContext
        $catalog=$null
        $null=Get-RegionalGroups $Server $root.defaultNamingContext @() -Structure $structure -GroupDiagnostics ([ref]$catalog)
        $valid=@($catalog | Where-Object { $_.GroupGuid -eq $target.GroupGuid -and $_.RegionalDN -ieq $target.RegionalDN -and $_.Status -eq 'RegionalIdentificada' })
        if ($valid.Count -ne 1) { throw 'Destino nao validado: use GUID de grupo regional GGS_Suporte_* com permissao Allow na Security da regional e sem Deny para o mesmo SID. Corporativo e ignorado.' }
        $previous=@(Read-RegionalDecisions $state | Where-Object { $_.Server -ieq $Server -and $_.Prefix -ieq $Prefix })
        if ($previous.Count -and $previous[-1].Active) { throw 'Ja existe decisao ativa. Revogue e execute nova coleta antes de substituir.' }
    }
    $event=[ordered]@{Id=[guid]::NewGuid().ToString(); RequestId=$RequestId; Server=$Server; Prefix=$Prefix.ToUpperInvariant();
        GroupGuid=[string]$target.GroupGuid; RegionalDN=$target.RegionalDN; Active=(-not $Revoke);
        ApprovedBy=$identity.Name; ApprovedBySid=$identity.User.Value; AtUtc=[datetime]::UtcNow.ToString('o'); Reason=$Reason}
    if ($PSCmdlet.ShouldProcess("$Server / $Prefix",'Registrar decisao de encaminhamento regional')) {
        Write-MaintenanceEvent (Join-Path $state 'regional-decisions.jsonl') $event
        'Decisao registrada com auditoria. Sera aplicada e revalidada na proxima coleta; AD e mensagens nao foram alterados.'
    }
} finally { $lock.Dispose() }
