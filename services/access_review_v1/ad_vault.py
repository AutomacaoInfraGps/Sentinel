"""Cofres da revisão separados por identidade Windows e protegidos por DPAPI."""
import ctypes
from ctypes import wintypes
import os
import re

from core.secret_store import DEFAULT_STORE_PATH, JsonSecretStore, SecretStoreError


def current_windows_sid():
    if os.name != 'nt':
        raise SecretStoreError('O cofre da revisão requer uma identidade Windows.')
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    api = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    api.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    api.OpenProcessToken.restype = wintypes.BOOL
    api.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                       wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    api.GetTokenInformation.restype = wintypes.BOOL
    api.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    api.ConvertSidToStringSidW.restype = wintypes.BOOL
    token = wintypes.HANDLE()
    value = wintypes.LPWSTR()
    try:
        if not api.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
            raise ctypes.WinError(ctypes.get_last_error())
        size = wintypes.DWORD()
        api.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))  # TokenUser
        if not size.value:
            raise ctypes.WinError(ctypes.get_last_error())
        buffer = ctypes.create_string_buffer(size.value)
        if not api.GetTokenInformation(token, 1, buffer, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
        if not api.ConvertSidToStringSidW(sid, ctypes.byref(value)):
            raise ctypes.WinError(ctypes.get_last_error())
        return value.value
    except OSError:
        raise SecretStoreError('Não foi possível identificar a conta Windows do cofre da revisão.') from None
    finally:
        if value:
            kernel.LocalFree(ctypes.cast(value, ctypes.c_void_p))
        if token:
            kernel.CloseHandle(token)


def _identity_store(directory):
    sid = current_windows_sid()
    if not isinstance(sid, str) or not re.fullmatch(r'S-1-\d+(?:-\d+)+', sid):
        raise SecretStoreError('Identidade Windows inválida para o cofre da revisão.')
    # Um diretório por SID permite conceder Modify apenas ao cofre da própria
    # conta, incluindo lock e substituição atômica, sem acesso ao cofre HTTP.
    path = DEFAULT_STORE_PATH.parent / directory / sid / 'secrets.json'
    return JsonSecretStore(path)


def ad_secret_store():
    return _identity_store('access-review-ad')


def review_secret_store():
    """Acessos web da revisão; não compartilha arquivo com a URL do backend."""
    return _identity_store('access-review-web')


def save_review_credentials(values, *, store=None, legacy=None, import_legacy=True):
    """Initialize a scoped vault without dropping other working web credentials."""
    from filelock import FileLock
    systems = ('zabbix', 'grafana', 'admanager', 'fortianalyzer', 'fortimanager')
    allowed = {f'access-review/{system}/{field}' for system in systems for field in ('username', 'password')}
    if not values or set(values) - allowed:
        raise SecretStoreError('Referencias fora do cofre web da revisao.')
    store = store if store is not None else review_secret_store()
    store.path.parent.mkdir(parents=True, exist_ok=True)
    # Serialize first initialization across registrations for different systems.
    # Never copy the shared HTTP/SQL/AD credentials into this identity's web vault.
    with FileLock(str(store.path)+'.migration.lock').acquire(timeout=10):
        combined = {}
        if import_legacy and not store.path.exists():
            legacy = legacy if legacy is not None else JsonSecretStore()
            if legacy.path.exists():
                references = [reference for reference in sorted(allowed) if legacy.contains(reference)]
                if references:
                    combined.update(legacy.get_many(references))
        combined.update(values)
        store.put_many(combined)
        if store.get_many(combined) != combined:
            raise SecretStoreError('Leitura de confirmacao divergente.')
