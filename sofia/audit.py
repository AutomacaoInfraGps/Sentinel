"""Privacy-conscious JSONL audit logging for SofIA requests."""

from datetime import datetime, timezone
import atexit
import json
import os
from pathlib import Path
from threading import Lock


_AUDIT_LOCK = Lock()
_AUDIT_PATH = Path(__file__).resolve().parents[1] / "logs" / "sofia_audit.jsonl"
_AUDIT_STREAM = None
_AUDIT_STREAM_PATH = None
_AUDIT_IDENTITY = None


def _open_append_stream(path):
    if os.name != 'nt':
        return path.open('a', encoding='utf-8')

    import ctypes
    from ctypes import wintypes
    import msvcrt

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create_file = kernel.CreateFileW
    create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                           wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create_file.restype = wintypes.HANDLE
    # Append-only; permite leitura e rotacao externa enquanto o arquivo fica aberto.
    handle = create_file(str(path), 0x0004, 0x0001 | 0x0002 | 0x0004, None, 4, 0x0080, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_APPEND | os.O_WRONLY | os.O_BINARY | os.O_NOINHERIT)
    except BaseException:
        close_handle = kernel.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle(handle)
        raise
    try:
        return os.fdopen(descriptor, 'a', encoding='utf-8')
    except BaseException:
        os.close(descriptor)
        raise


def _close_audit_stream():
    global _AUDIT_STREAM, _AUDIT_STREAM_PATH, _AUDIT_IDENTITY
    stream = _AUDIT_STREAM
    _AUDIT_STREAM = _AUDIT_STREAM_PATH = _AUDIT_IDENTITY = None
    if stream is not None:
        stream.close()


def close_audit_log():
    with _AUDIT_LOCK:
        _close_audit_stream()


atexit.register(close_audit_log)


def _append_event(encoded):
    global _AUDIT_STREAM, _AUDIT_STREAM_PATH, _AUDIT_IDENTITY
    path = Path(_AUDIT_PATH).absolute()
    with _AUDIT_LOCK:
        try:
            stat = path.stat()
            identity = (stat.st_dev, stat.st_ino)
        except FileNotFoundError:
            identity = None
        if (_AUDIT_STREAM is None or _AUDIT_STREAM.closed
                or _AUDIT_STREAM_PATH != path or _AUDIT_IDENTITY != identity):
            _close_audit_stream()
            path.parent.mkdir(parents=True, exist_ok=True)
            _AUDIT_STREAM = _open_append_stream(path)
            _AUDIT_STREAM_PATH = path
            stat = os.fstat(_AUDIT_STREAM.fileno())
            _AUDIT_IDENTITY = (stat.st_dev, stat.st_ino)
        try:
            _AUDIT_STREAM.write(encoded)
            # Mesma confirmacao sincrona de antes, sem reabrir/fechar por evento.
            _AUDIT_STREAM.flush()
        except BaseException:
            _close_audit_stream()
            raise


def registrar_evento_sofia(
    *,
    usuario,
    status,
    tamanho_mensagem,
    endereco_remoto=None,
    detalhe=None,
    acao="chat:basic",
):
    """Append request metadata without storing conversation contents."""
    event = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "usuario": str(usuario or "desconhecido"),
        "acao": str(acao or "chat:basic"),
        "status": str(status),
        "tamanho_mensagem": int(tamanho_mensagem or 0),
        "endereco_remoto": str(endereco_remoto or ""),
    }
    if detalhe:
        event["detalhe"] = str(detalhe)[:160]

    _append_event(json.dumps(event, ensure_ascii=False) + "\n")

