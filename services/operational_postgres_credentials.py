"""SQL password scoped to the current Windows SID, with legacy compatibility."""

import os
import re

from core.secret_store import DEFAULT_STORE_PATH, JsonSecretStore, SecretStoreError

REFERENCE = 'sentinel/postgresql/collector/password'
IDENTITY_ROOT = DEFAULT_STORE_PATH.parent/'postgresql'


def identity_store():
    from services.access_review_v1.ad_vault import current_windows_sid
    sid = current_windows_sid()
    if not isinstance(sid, str) or not re.fullmatch(r'S-1-\d+(?:-\d+)+', sid):
        raise SecretStoreError('Identidade Windows invalida para o cofre SQL.')
    return JsonSecretStore(IDENTITY_ROOT/sid/'secrets.json')


def read_collector_password():
    if os.name == 'nt':
        store = identity_store()
        try:
            store.path.stat()
        except FileNotFoundError:
            pass
        else:
            # A present but unreadable/corrupt/incomplete identity vault must
            # fail closed, never consult a different Windows user's vault.
            return store.get(REFERENCE)
    return JsonSecretStore().get(REFERENCE)
