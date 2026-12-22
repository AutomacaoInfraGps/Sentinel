"""Sessões locais via WTS. Nunca usa logoff, shell ou parsing de quser."""
import ctypes
from ctypes import wintypes as w
from dataclasses import dataclass
import os

TITLE = 'Sentinel — Revisão de acessos aguardando'
NOTICE = ('O Rigel atingiu o limite de sessões e existe uma revisão de acessos aguardando '
          'execução. Você concorda em liberar sua conexão para o processo? '
          'Ao aceitar, sua conexão será encerrada em 3 minutos.')


@dataclass(frozen=True)
class Session:
    id: int
    account: str
    state: int
    protocol: int
    logon: int

    @property
    def identity(self):
        return self.id, self.account.casefold(), self.logon

    @property
    def active_rdp(self):
        return self.state == 0 and self.protocol == 2


class SessionError(OSError):
    def __init__(self, code, native=None):
        from .errors import MESSAGES
        super().__init__(MESSAGES[code])
        self.code = code
        self.winerror = native


class _SessionInfo(ctypes.Structure):
    _fields_ = [('id', w.DWORD), ('name', w.LPWSTR), ('state', ctypes.c_int)]


class _Info(ctypes.Structure):
    _fields_ = [(name, w.DWORD) for name in (
        'state', 'id', 'in_bytes', 'out_bytes', 'in_frames', 'out_frames', 'in_compressed', 'out_compressed')]
    _fields_ += [('station', w.WCHAR * 32), ('domain', w.WCHAR * 17), ('user', w.WCHAR * 21)]
    _fields_ += [(name, ctypes.c_longlong) for name in ('connect', 'disconnect', 'input', 'logon', 'now')]


class WindowsSessions:
    """O executor precisa de Query Information, Message e Disconnect no Rigel."""
    def __init__(self):
        if os.name != 'nt':
            raise SessionError('SESSION_QUERY_FAILED')
        self.api = ctypes.WinDLL('wtsapi32', use_last_error=True)
        self.api.WTSEnumerateSessionsW.argtypes = [w.HANDLE, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.POINTER(_SessionInfo)), ctypes.POINTER(w.DWORD)]
        self.api.WTSEnumerateSessionsW.restype = w.BOOL
        self.api.WTSQuerySessionInformationW.argtypes = [w.HANDLE, w.DWORD, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(w.DWORD)]
        self.api.WTSQuerySessionInformationW.restype = w.BOOL
        self.api.WTSFreeMemory.argtypes = [ctypes.c_void_p]
        self.api.WTSFreeMemory.restype = None
        self.api.WTSSendMessageW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, w.DWORD, w.LPWSTR, w.DWORD, w.DWORD, w.DWORD, ctypes.POINTER(w.DWORD), w.BOOL]
        self.api.WTSSendMessageW.restype = w.BOOL
        self.api.WTSDisconnectSession.argtypes = [w.HANDLE, w.DWORD, w.BOOL]
        self.api.WTSDisconnectSession.restype = w.BOOL

    def _query(self, session_id, kind, structure):
        data, size = ctypes.c_void_p(), w.DWORD()
        if not self.api.WTSQuerySessionInformationW(None, session_id, kind, ctypes.byref(data), ctypes.byref(size)):
            raise SessionError('SESSION_QUERY_FAILED', ctypes.get_last_error())
        try:
            if size.value < ctypes.sizeof(structure):
                raise SessionError('SESSION_QUERY_FAILED')
            return structure.from_buffer_copy(ctypes.string_at(data, ctypes.sizeof(structure)))
        finally:
            self.api.WTSFreeMemory(data)

    def sessions(self):
        data, count = ctypes.POINTER(_SessionInfo)(), w.DWORD()
        if not self.api.WTSEnumerateSessionsW(None, 0, 1, ctypes.byref(data), ctypes.byref(count)):
            raise SessionError('SESSION_QUERY_FAILED', ctypes.get_last_error())
        try:
            result = []
            for index in range(count.value):
                item = data[index]
                # Sessão 0 e listeners não são sessões de usuários.
                if item.id == 0 or item.state not in (0, 1, 4):
                    continue
                info = self._query(item.id, 24, _Info)
                if not info.user:
                    continue
                protocol = self._query(item.id, 16, w.WORD).value
                result.append(Session(item.id, f'{info.domain}\\{info.user}', item.state, protocol, info.logon))
            return result
        finally:
            self.api.WTSFreeMemory(data)

    def ask(self, session, requester):
        try:
            return self.ask_result(session, requester) == 6
        except SessionError as exc:
            if exc.code != 'SESSION_NOTICE_TIMEOUT':
                raise
            import logging
            logging.getLogger(__name__).warning('code=SESSION_NOTICE_TIMEOUT session_id=%s authorization=false', session.id)
            return False

    def ask_result(self, session, requester, instruction=None):
        from .session_notice import bounded_question
        return bounded_question(session, requester, instruction)

    def native_question(self, session, requester, instruction=None, trace=None):
        from .attribution import manual_attribution
        if trace:
            trace('SESSION_REVALIDATING')
        if not any(current.identity == session.identity and current.active_rdp for current in self.sessions()):
            raise SessionError('SESSION_QUERY_FAILED')
        # Valida tamanho e caracteres antes de compor o texto da caixa nativa.
        manual_attribution(requester)
        message = f'Solicitado por: {requester}\n\n{NOTICE}'
        if instruction:
            message = f'{instruction}\n\nSolicitado por: {requester}'
        response = w.DWORD()
        if trace:
            trace('NATIVE_STARTED')
        # MB_YESNO | MB_ICONQUESTION | MB_DEFBUTTON2: Não é o padrão.
        if not self.api.WTSSendMessageW(None, session.id, TITLE, len(TITLE.encode('utf-16-le')),
                                       message, len(message.encode('utf-16-le')), 0x124, 90,
                                       ctypes.byref(response), True):
            raise SessionError('SESSION_NOTICE_FAILED', ctypes.get_last_error())
        if trace:
            trace('NATIVE_RETURNED', response=response.value)
        return response.value  # IDYES=6, IDNO=7, IDTIMEOUT=32000.

    def disconnect(self, session):
        current = next((s for s in self.sessions() if s.identity == session.identity), None)
        if not current or not current.active_rdp:
            return False
        if not self.api.WTSDisconnectSession(None, session.id, True):
            raise SessionError('SESSION_DISCONNECT_FAILED', ctypes.get_last_error())
        return True
