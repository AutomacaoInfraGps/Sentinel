"""Inicia somente o coletor AD com credencial DPAPI e perfil Windows proprio."""
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from core.secret_store import SecretStoreError
from .ad_vault import ad_secret_store
from .attribution import validate_attribution
from .errors import MESSAGES

REFERENCES = ('access-review/ad/username', 'access-review/ad/password')
ACCOUNT_PATTERN = re.compile(r'^[A-Za-z0-9_.-]+\\[A-Za-z0-9_.@$-]+$')
CONTEXT_ENV = frozenset({
    'SENTINEL_ACCESS_REVIEW_HOME', 'SENTINEL_ACCESS_REVIEW_CODE',
    'SENTINEL_ACCESS_REVIEW_PYTHON', 'SENTINEL_ACCESS_REVIEW_PROGRESS_FILE',
    'SENTINEL_ACCESS_REVIEW_TRIGGER', 'SENTINEL_ACCESS_REVIEW_REQUESTER',
    'SENTINEL_AD_LOCAL_GPO_ID',
    'SENTINEL_ACCESS_REVIEW_SERVERS',
})


class ServiceAccountError(OSError):
    def __init__(self, message, code='SERVICE_LOGON'):
        super().__init__(message)
        self.code = code


def service_credentials(store=None):
    try:
        values = (store if store is not None else ad_secret_store()).get_many(list(REFERENCES))
        username, password = (values[key] for key in REFERENCES)
        if not isinstance(username, str) or not ACCOUNT_PATTERN.fullmatch(username) or not isinstance(password, str) or not password:
            raise ValueError()
        return username, password
    except PermissionError:
        raise ServiceAccountError(MESSAGES['VAULT_ACCESS_DENIED'], 'VAULT_ACCESS_DENIED') from None
    except (SecretStoreError, ValueError, KeyError, TypeError):
        raise ServiceAccountError('A conta de serviço do AD não está disponível no cofre do executor.', 'VAULT_UNAVAILABLE') from None


def is_service_requester(requester, store=None):
    username, _ = service_credentials(store)
    return requester.casefold() in {username.casefold(), username.split('\\', 1)[1].casefold()}


class WindowsLogonProcess:
    """Interface minima de Popen; senha nunca passa por argumentos, ambiente ou disco."""
    def __init__(self, command, username, password, cwd):
        if os.name != 'nt':
            raise ServiceAccountError('O executor da conta de serviço requer Windows.')
        self.args = command
        self.returncode = None
        self._handle = None
        self._thread_handle = None
        self._kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        advapi = ctypes.WinDLL('advapi32', use_last_error=True)

        class StartupInfo(ctypes.Structure):
            _fields_ = [('cb', wintypes.DWORD), ('reserved', wintypes.LPWSTR),
                        ('desktop', wintypes.LPWSTR), ('title', wintypes.LPWSTR)] + [
                (name, wintypes.DWORD) for name in ('x', 'y', 'width', 'height', 'columns', 'rows', 'fill', 'flags')
            ] + [('show', wintypes.WORD), ('reserved_size', wintypes.WORD),
                 ('reserved_bytes', ctypes.c_void_p), ('stdin', wintypes.HANDLE),
                 ('stdout', wintypes.HANDLE), ('stderr', wintypes.HANDLE)]

        class ProcessInfo(ctypes.Structure):
            _fields_ = [('process', wintypes.HANDLE), ('thread', wintypes.HANDLE),
                        ('pid', wintypes.DWORD), ('tid', wintypes.DWORD)]

        advapi.CreateProcessWithLogonW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, ctypes.c_void_p,
            wintypes.LPCWSTR, ctypes.POINTER(StartupInfo), ctypes.POINTER(ProcessInfo)]
        advapi.CreateProcessWithLogonW.restype = wintypes.BOOL
        self._kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self._kernel.WaitForSingleObject.restype = wintypes.DWORD
        self._kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        self._kernel.GetExitCodeProcess.restype = wintypes.BOOL
        self._kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self._kernel.TerminateProcess.restype = wintypes.BOOL
        self._kernel.ResumeThread.argtypes = [wintypes.HANDLE]
        self._kernel.ResumeThread.restype = wintypes.DWORD
        self._kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel.CloseHandle.restype = wintypes.BOOL
        domain, user = username.split('\\', 1)
        startup = StartupInfo()
        startup.cb = ctypes.sizeof(startup)
        startup.title = 'Sentinel - Revisao AD'
        info = ProcessInfo()
        secret = ctypes.create_unicode_buffer(password)
        line = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
        try:
            # LOGON_WITH_PROFILE, CREATE_NEW_CONSOLE | CREATE_SUSPENDED; ambiente do Windows
            # para a conta de destino, sem herdar USERPROFILE/APPDATA do Sentinel.
            ok = advapi.CreateProcessWithLogonW(user, domain, secret, 1, command[0], line,
                                              0x14, None, str(cwd), ctypes.byref(startup), ctypes.byref(info))
            if not ok:
                error = ServiceAccountError('Não foi possível iniciar o executor AD.')
                error.winerror = ctypes.get_last_error()
                raise error
            self._handle, self.pid = info.process, int(info.pid)
            self._thread_handle = info.thread
        finally:
            ctypes.memset(ctypes.addressof(secret), 0, ctypes.sizeof(secret))

    def resume(self):
        if self._kernel.ResumeThread(self._thread_handle) == 0xFFFFFFFF:
            raise ServiceAccountError('Não foi possível iniciar a coleta AD protegida.')
        self._kernel.CloseHandle(self._thread_handle)
        self._thread_handle = None

    def poll(self):
        if self.returncode is not None:
            return self.returncode
        result = self._kernel.WaitForSingleObject(self._handle, 0)
        if result == 0x102:
            return None
        if result != 0:
            raise ServiceAccountError('Não foi possível consultar o executor AD.')
        code = wintypes.DWORD()
        if not self._kernel.GetExitCodeProcess(self._handle, ctypes.byref(code)):
            raise ServiceAccountError('Não foi possível consultar o resultado do executor AD.')
        self.returncode = int(code.value)
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is not None:
            return self.returncode
        milliseconds = 0xFFFFFFFF if timeout is None else min(0xFFFFFFFE, max(0, int(timeout * 1000)))
        result = self._kernel.WaitForSingleObject(self._handle, milliseconds)
        if result == 0x102:
            raise subprocess.TimeoutExpired(self.args, timeout)
        if result != 0:
            raise ServiceAccountError('Não foi possível aguardar o executor AD.')
        return self.poll()

    def kill(self):
        if self.poll() is None and not self._kernel.TerminateProcess(self._handle, 1):
            raise ServiceAccountError('Não foi possível interromper o executor AD.')

    terminate = kill

    def close(self):
        if self._thread_handle:
            self._kernel.CloseHandle(self._thread_handle)
            self._thread_handle = None
        if self._handle:
            self._kernel.CloseHandle(self._handle)
            self._handle = None


def start_ad_service_process(command, *, cwd, env, store=None, process_factory=WindowsLogonProcess, **unused):
    username, password = service_credentials(store)
    try:
        context = validate_attribution({'trigger': env.get('SENTINEL_ACCESS_REVIEW_TRIGGER'),
                                        'requester': env.get('SENTINEL_ACCESS_REVIEW_REQUESTER') or None})
    except ValueError:
        raise ServiceAccountError('A autoria da revisão AD não foi informada pelo executor.') from None
    if context['requester'] and context['requester'].casefold() in {username.casefold(), username.split('\\', 1)[1].casefold()}:
        raise ServiceAccountError('Utilize uma conta pessoal para solicitar a revisão.')
    code = Path(env['SENTINEL_ACCESS_REVIEW_CODE']).resolve()
    powershell = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    runtime = Path(cwd) / 'runtime'
    runtime.mkdir(parents=True, exist_ok=True)
    output = command[command.index('-SaidaAD') + 1]
    if output not in {'evidencias', 'xlsx', 'ambos'}:
        raise ServiceAccountError('Saída AD inválida.')
    safe_env = {key: value for key, value in env.items() if key in CONTEXT_ENV}
    if 'SENTINEL_ACCESS_REVIEW_SERVERS' in safe_env:
        from .server_selection import normalize_selection
        try:
            selected = json.loads(safe_env['SENTINEL_ACCESS_REVIEW_SERVERS'])
            if not isinstance(selected, list):
                raise ValueError()
            safe_env['SENTINEL_ACCESS_REVIEW_SERVERS'] = json.dumps(normalize_selection(selected))
        except (ValueError, TypeError):
            raise ServiceAccountError('Seleção de servidores inválida no contexto do coletor AD.') from None
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', prefix='ad-context-', suffix='.json', dir=runtime, delete=False) as stream:
        path = Path(stream.name)
        json.dump({'env': safe_env,
                   'identity_hash': hashlib.sha256(username.lower().encode('utf-8')).hexdigest()}, stream)
    try:
        launch = [str(powershell), '-NoLogo', '-NoProfile', '-File', str(code / 'Executar-AD-Servico.ps1'),
                  '-Contexto', str(path), '-SaidaAD', output]
        process = process_factory(launch, username, password, cwd)
        process.context_path = path
        return process
    except Exception as exc:
        path.unlink(missing_ok=True)
        if isinstance(exc, ServiceAccountError):
            raise
        raise ServiceAccountError('Não foi possível iniciar o coletor na conta de serviço. Confira o cofre e as permissões locais.') from None
