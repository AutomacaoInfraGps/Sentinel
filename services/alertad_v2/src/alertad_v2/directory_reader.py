"""Read-only AD adapter using current Windows identity; inert until explicitly called."""
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess

from .directory_tasks import DirectoryUnavailable, PasswordFacts, LockoutFacts


SCRIPT = r'''
$ErrorActionPreference = 'Stop'
$WarningPreference = 'SilentlyContinue'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
try {
    Import-Module ActiveDirectory -ErrorAction Stop
    $querySidV2 = [string]$env:ALERTAD_V2_QUERY_SID
    if ($querySidV2 -notmatch '^S-1-5-21-(\d+-){3}\d+$') { throw 'Invalid query identity' }
    $queryServerV2 = (Get-ADDomain -ErrorAction Stop).PDCEmulator
    $queryUserV2 = Get-ADUser -Identity $querySidV2 -Server $queryServerV2 -Properties @(
        'pwdLastSet','PasswordNeverExpires','msDS-UserPasswordExpiryTimeComputed','LockedOut'
    ) -ErrorAction Stop
    $rawExpiryV2 = $queryUserV2.'msDS-UserPasswordExpiryTimeComputed'
    if ($null -eq $rawExpiryV2 -or $queryUserV2.LockedOut -isnot [bool] -or
        $queryUserV2.PasswordNeverExpires -isnot [bool] -or $null -eq $queryUserV2.pwdLastSet) {
        throw 'Incomplete directory response'
    }
    $neverV2 = $queryUserV2.PasswordNeverExpires -or ([Int64]$rawExpiryV2 -eq [Int64]::MaxValue)
    $mustChangeV2 = -not $neverV2 -and (([Int64]$queryUserV2.pwdLastSet -eq 0) -or ([Int64]$rawExpiryV2 -eq 0))
    $expiresV2 = $null
    $lastSetV2 = $null
    if (-not $neverV2 -and -not $mustChangeV2) {
        $expiresV2 = [DateTime]::FromFileTimeUtc([Int64]$rawExpiryV2).ToString('o')
    }
    if ([Int64]$queryUserV2.pwdLastSet -gt 0) {
        $lastSetV2 = [DateTime]::FromFileTimeUtc([Int64]$queryUserV2.pwdLastSet).ToString('o')
    }
    @{status='OK';expires_at=$expiresV2;last_set=$lastSetV2;never_expires=[bool]$neverV2;
      must_change=[bool]$mustChangeV2;locked=$queryUserV2.LockedOut} | ConvertTo-Json -Compress
} catch {
    @{status='unavailable'} | ConvertTo-Json -Compress
}
'''


@dataclass(frozen=True)
class DirectorySnapshot:
    password: PasswordFacts
    lockout: LockoutFacts


class PowerShellDirectoryReader:
    def __init__(self, *, runner=None):
        self.runner = runner or subprocess.run

    def read_snapshot(self, account):
        if not isinstance(account, str) or not re.fullmatch(r'S-1-5-21-(?:\d+-){3}\d+', account):
            raise ValueError('domain SID required')
        environment = os.environ.copy()
        environment['ALERTAD_V2_QUERY_SID'] = account
        executable = Path(environment.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        try:
            completed = self.runner([str(executable), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', SCRIPT],
                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=15,
                env=environment, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=False)
        except (subprocess.TimeoutExpired, OSError):
            raise DirectoryUnavailable('directory_process_unavailable') from None
        try:
            if completed.returncode != 0 or len(completed.stdout.encode('utf-8')) > 65536:
                raise ValueError('invalid response size or exit')
            body = json.loads(completed.stdout.lstrip('\ufeff').strip())
            if not isinstance(body, dict) or body.get('status') != 'OK':
                raise ValueError('directory unavailable')
            def date(key):
                value = body[key]
                return datetime.fromisoformat(value.replace('Z', '+00:00')) if value is not None else None
            return DirectorySnapshot(PasswordFacts(date('expires_at'), date('last_set'), body['never_expires'], body['must_change']),
                                     LockoutFacts(body['locked']))
        except (ValueError, KeyError, TypeError, AttributeError):
            raise DirectoryUnavailable('invalid_directory_response') from None

    def read_password(self, account):
        return self.read_snapshot(account).password

    def read_lockout(self, account):
        return self.read_snapshot(account).lockout
