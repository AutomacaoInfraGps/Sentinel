"""Cofre AD separado por identidade Windows e protegido por DPAPI CurrentUser."""
import ctypes
from ctypes import wintypes
import os
import re

from core.secret_store import DEFAULT_STORE_PATH, JsonSecretStore, SecretStoreError


def current_windows_sid():
    if os.name != 'nt':
        raise SecretStoreError('O cofre AD requer uma identidade Windows.')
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
        raise SecretStoreError('Não foi possível identificar a conta Windows do cofre AD.') from None
    finally:
        if value:
            kernel.LocalFree(ctypes.cast(value, ctypes.c_void_p))
        if token:
            kernel.CloseHandle(token)


def ad_secret_store():
    sid = current_windows_sid()
    if not isinstance(sid, str) or not re.fullmatch(r'S-1-\d+(?:-\d+)+', sid):
        raise SecretStoreError('Identidade Windows inválida para o cofre AD.')
    # Um diretório por SID permite conceder Modify apenas ao cofre da própria
    # conta, incluindo lock e substituição atômica, sem acesso ao cofre HTTP.
    path = DEFAULT_STORE_PATH.parent / 'access-review-ad' / sid / 'secrets.json'
    return JsonSecretStore(path)
