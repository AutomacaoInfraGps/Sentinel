"""Explicit primary jobs selection. Partial/invalid selection never falls back."""

import json
import os
from pathlib import Path
from threading import Lock

from services.switch_update_jobs_repository import SwitchJobsError

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/switch-update-jobs-storage.json'
REQUIRED_PATH = ROOT / 'instance/switch-update-jobs-sql-only.json'
_vault = None
_vault_lock = Lock()


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SwitchJobsError('dados_invalidos')
        result[key] = value
    return result


def enabled():
    try:
        required = REQUIRED_PATH.exists()
        if not required and not CONFIG_PATH.exists():
            return False
        guard = json.loads(REQUIRED_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
        config = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
        if (not isinstance(guard, dict) or set(guard) != {'version'}
                or type(guard['version']) is not int or guard['version'] != 1
                or config != {'backend': 'postgresql'}):
            raise SwitchJobsError()
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise SwitchJobsError()
        from services import switch_firmware_inventory_storage as inventory
        if inventory.enabled() is not True:
            raise SwitchJobsError('conflito')
        return True
    except SwitchJobsError:
        raise
    except Exception:
        raise SwitchJobsError() from None


def connect():
    if not enabled():
        raise SwitchJobsError('conflito')
    from services.switch_update_jobs_vault import SwitchJobsVault
    from services.switch_update_jobs_session import SwitchJobsSession
    global _vault
    with _vault_lock:
        if _vault is None:
            _vault = SwitchJobsVault()
        vault = _vault
    # The shared object contains only the encrypted store handle. Each actual
    # secret read/write rechecks permissions; resolved values stay query-local.
    return SwitchJobsSession(vault)
