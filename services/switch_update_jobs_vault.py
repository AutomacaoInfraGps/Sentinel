"""Dedicated machine-DPAPI references for explicitly selected SQL firmware jobs.

The directory must already have a restricted Windows ACL. This module never
changes permissions, selects a backend, imports the scheduler or opens SQL.
"""

import base64
from datetime import datetime, timezone
import os
from pathlib import Path
import stat
import subprocess

from core.secret_store import (
    DpapiLocalMachineProtector, JsonSecretStore, _InterprocessFileLock,
)
from services.switch_update_jobs_repository import SwitchJobsError, reference


DIRECTORY = Path(__file__).resolve().parents[1] / '.credentials' / 'switch-update-jobs'


class JobsMachineProtector(DpapiLocalMachineProtector):
    name = 'sentinel-switch-jobs-dpapi-machine-v1'
    _ENTROPY = b'ATT-Switches/scheduler/v0.1'


def verify_directory(directory):
    """Require an existing private local directory before even creating a lock."""
    if os.name != 'nt':
        raise SwitchJobsError('credenciais_pendentes')
    directory = Path(directory).absolute()
    for item in [*directory.parents, directory]:
        info = item.stat()
        if (not stat.S_ISDIR(info.st_mode)
                or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise SwitchJobsError('credenciais_pendentes')
    # Pass the path as data in a child environment, never interpolate shell code.
    policy = r"""
$ErrorActionPreference='Stop'
$a=Get-Acl -LiteralPath $env:SENTINEL_JOBS_VAULT_DIRECTORY
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$allowed=@($sid,'S-1-5-18','S-1-5-32-544')
$owner=$a.GetOwner([Security.Principal.SecurityIdentifier]).Value
$bad=@($a.Access | Where-Object {
  $_.AccessControlType -eq 'Allow' -and
  $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value -notin $allowed
})
if (-not $a.AreAccessRulesProtected -or $bad.Count -gt 0 -or $owner -notin $allowed) { exit 1 }
foreach ($file in Get-ChildItem -LiteralPath $env:SENTINEL_JOBS_VAULT_DIRECTORY -Force) {
  $f=Get-Acl -LiteralPath $file.FullName
  if ($f.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $allowed) { exit 1 }
  foreach ($rule in $f.Access) {
    if ($rule.AccessControlType -eq 'Allow' -and
        $rule.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value -notin $allowed) { exit 1 }
  }
}
"""
    env = dict(os.environ, SENTINEL_JOBS_VAULT_DIRECTORY=str(directory))
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', policy],
                            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=15, check=False)
    if result.returncode != 0:
        raise SwitchJobsError('credenciais_pendentes')
    # Existing files must inherit only that policy, including the lock file.
    for item in directory.iterdir():
        info = item.lstat()
        if (not stat.S_ISREG(info.st_mode)
                or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise SwitchJobsError('credenciais_pendentes')
    return True


class SwitchJobsVault:
    def __init__(self, directory=DIRECTORY, *, protector=None, directory_guard=verify_directory):
        self.directory = Path(directory)
        self._guard = directory_guard
        self._check_directory()
        self._store = JsonSecretStore(self.directory / 'credentials.json',
                                      protector=protector or JobsMachineProtector())

    def _check_directory(self):
        try:
            if self._guard(self.directory) is not True:
                raise ValueError()
        except Exception:
            raise SwitchJobsError('credenciais_pendentes') from None

    def _decode(self, entry):
        if not isinstance(entry, dict) or not isinstance(entry.get('ciphertext'), str):
            raise ValueError()
        return self._store.protector.unprotect(base64.b64decode(entry['ciphertext'], validate=True))

    @staticmethod
    def _validate_ref(ref, kind):
        prefix = 'sentinel/switch-updates/job/'
        if not isinstance(ref, str) or not ref.startswith(prefix):
            raise SwitchJobsError('dados_invalidos')
        job_id, sep, actual_kind = ref[len(prefix):].partition('/')
        if not sep or actual_kind != kind or reference(job_id, kind) != ref:
            raise SwitchJobsError('dados_invalidos')
        return ref

    def prepare_usernames(self, values):
        """Atomic, idempotent preparation; never overwrite an existing reference.

        Entries survive SQL rollback/uncertain commit. A later retry compares
        their exact values instead of replacing or deleting possible references.
        """
        prepared = {}
        for ref, value in values:
            self._validate_ref(ref, 'username')
            if (ref in prepared or not isinstance(value, str) or not value
                    or '\x00' in value or len(value) > 16000):
                raise SwitchJobsError('dados_invalidos')
            prepared[ref] = value
        return self._insert_missing(prepared)

    def prepare_job(self, job_id, username, protected_password):
        """Wrap the scheduler's existing DPAPI blob without decrypting it."""
        if (not isinstance(username, str) or not username or '\x00' in username
                or len(username) > 16000 or not isinstance(protected_password, bytes)
                or not protected_password or len(protected_password) > 65536):
            raise SwitchJobsError('dados_invalidos')
        user_ref, password_ref = reference(job_id, 'username'), reference(job_id, 'password')
        self._insert_missing({user_ref: username,
                              password_ref: base64.b64encode(protected_password).decode('ascii')})
        return user_ref, password_ref

    def _insert_missing(self, prepared):
        self._check_directory()
        try:
            with _InterprocessFileLock(self._store.lock_path):
                payload = self._store._load_unlocked()
                missing = {}
                for ref, value in prepared.items():
                    if ref in payload['entries']:
                        if self._decode(payload['entries'][ref]) != value:
                            raise SwitchJobsError('conflito')
                    else:
                        cipher = self._store.protector.protect(value)
                        if self._store.protector.unprotect(cipher) != value:
                            raise ValueError()
                        missing[ref] = {'ciphertext': base64.b64encode(cipher).decode('ascii'),
                                        'updated_at': datetime.now(timezone.utc).isoformat()}
                if missing:
                    payload['entries'].update(missing)
                    self._store._save_unlocked(payload)
                return len(missing)
        except SwitchJobsError:
            raise
        except Exception:
            raise SwitchJobsError('credenciais_pendentes') from None

    def username(self, ref):
        return self._read(ref, 'username')

    def usernames(self, refs):
        refs = tuple(dict.fromkeys(refs))
        for ref in refs:
            self._validate_ref(ref, 'username')
        if not refs:
            return {}
        self._check_directory()
        try:
            values = self._store.get_many(refs)
            if any(not isinstance(v, str) or not v or '\x00' in v for v in values.values()):
                raise ValueError()
            return values
        except Exception:
            raise SwitchJobsError('credenciais_pendentes') from None

    def discard_passwords(self, refs):
        """Called only after the SQL session proves final state under its fence."""
        refs = tuple(dict.fromkeys(refs))
        for ref in refs:
            self._validate_ref(ref, 'password')
        if not refs:
            return 0
        self._check_directory()
        try:
            with _InterprocessFileLock(self._store.lock_path):
                payload = self._store._load_unlocked()
                count = 0
                for ref in refs:
                    count += payload['entries'].pop(ref, None) is not None
                if count:
                    self._store._save_unlocked(payload)
                return count
        except Exception:
            raise SwitchJobsError('credenciais_pendentes') from None

    def password_blob(self, ref):
        encoded = self._read(ref, 'password')
        try:
            value = base64.b64decode(encoded, validate=True)
            if not value or len(value) > 65536:
                raise ValueError()
            return value
        except Exception:
            raise SwitchJobsError('credenciais_pendentes') from None

    def _read(self, ref, kind):
        self._validate_ref(ref, kind)
        self._check_directory()
        try:
            value = self._store.get(ref)
            if not isinstance(value, str) or not value or '\x00' in value:
                raise ValueError()
            return value
        except Exception:
            raise SwitchJobsError('credenciais_pendentes') from None

    def verify_usernames(self, values):
        values = tuple(values)
        resolved = self.usernames(ref for ref, _ in values)
        return all(resolved[ref] == value for ref, value in values)
