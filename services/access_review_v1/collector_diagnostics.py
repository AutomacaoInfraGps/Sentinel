"""Diagnóstico de subprocessos sem persistir stdout, URLs ou mensagens livres."""
import errno
import io
import json
from pathlib import Path
import re
import threading
import time
from uuid import uuid4


TAIL_LIMIT = 32768
EXCEPTION_TYPES = (
    'ModuleNotFoundError', 'ImportError', 'PermissionError', 'FileNotFoundError',
    'NotADirectoryError', 'JSONDecodeError', 'KeyError', 'ValueError',
    'TimeoutError', 'RuntimeError', 'OSError', 'Error',
)
MODULES = frozenset({
    'playwright', 'playwright.sync_api', 'PIL', 'lxml', 'filelock', 'psutil',
    'psycopg', 'greenlet', 'pyee', 'core', 'services', 'access_review_progress',
    'access_review_credentials', 'document_metadata', 'collection_completion',
    'windows_evidence', 'paginated_users',
})
FILES = frozenset({
    'auditoria_linux_web.py', 'auditoria_firewalls_web.py',
    'auditoria_admanager_web.py', 'access_review_credentials.py',
    'access_review_progress.py', 'collection_completion.py', 'document_metadata.py',
    'windows_evidence.py', 'paginated_users.py', 'ad_vault.py', 'secret_store.py',
    'render_auditoria_linux.py', 'render_auditoria_firewalls.py',
    'render_auditoria_admanager.py', 'execute.ps1', 'pathlib.py', '__init__.py',
})


def classify_output(text):
    """Só categorias e identificadores conhecidos atravessam esta fronteira."""
    result = {'code': 'COLLECTION_FAILED', 'exception_types': [], 'locations': []}
    for name in EXCEPTION_TYPES:
        if re.search(r'\b' + name + r'\b', text):
            result['exception_types'].append(name)
    for filename, line in re.findall(r'File "([^"\r\n]+)", line (\d{1,6})', text):
        name = filename.replace('\\', '/').rsplit('/', 1)[-1]
        if name in FILES:
            location = {'file': name, 'line': int(line)}
            if location not in result['locations']:
                result['locations'].append(location)
    for line in re.findall(r'execute\.ps1:(\d{1,6})', text):
        result['locations'].append({'file': 'execute.ps1', 'line': int(line)})
    result['locations'] = result['locations'][-12:]
    for field, pattern in (('winerror', r'\[WinError (\d{1,5})\]'),
                           ('errno', r'\[Errno (\d{1,3})\]')):
        match = re.search(pattern, text)
        if match:
            result[field] = int(match[1])
    missing = re.search(r"No module named ['\"]([A-Za-z0-9_.]+)['\"]", text)
    if missing:
        result['missing_module'] = missing[1] if missing[1] in MODULES else 'NOT_CATALOGUED'
    lower = text.casefold()
    if 'permissionerror' in lower or 'access is denied' in lower or 'acesso negado' in lower:
        result['code'] = 'ACCESS_DENIED'
    elif missing or 'modulenotfounderror' in lower or 'importerror' in lower:
        result['code'] = 'COLLECTOR_DEPENDENCY_MISSING'
    elif any(marker in lower for marker in ('filenotfounderror', 'cannot find path', 'input_file_missing:')):
        result['code'] = 'INPUT_FILE_MISSING'
    elif 'jsondecodeerror' in lower or 'configuração ausente:' in lower or 'configuracao ausente:' in lower:
        result['code'] = 'COLLECTOR_CONFIG_INVALID'
    elif 'credenciais da area indisponiveis no cofre' in lower:
        result['code'] = 'VAULT_UNAVAILABLE'
    elif any(marker in lower for marker in (
        'executable doesn\'t exist', 'executable doesn’t exist',
        'chromium distribution', 'browser was not found',
    )):
        result['code'] = 'COLLECTOR_BROWSER_UNAVAILABLE'
    elif re.search(r'\b(?:net::)?ERR_CERT_[A-Z_]+\b', text):
        result['code'] = 'COLLECTOR_CERTIFICATE_INVALID'
    elif 'timeouterror' in lower:
        result['code'] = 'COLLECTION_TIMEOUT'
    return result


class CollectorOutput:
    """Drena ambos os pipes em paralelo; mantém apenas caudas limitadas na memória."""

    def __init__(self, process):
        self._lock = threading.Lock()
        self._tails = {'stdout': b'', 'stderr': b''}
        self._counts = {'stdout': 0, 'stderr': 0}
        self._errors = set()
        self._threads = []
        for name in self._tails:
            stream = getattr(process, name, None)
            if isinstance(stream, io.IOBase):
                thread = threading.Thread(target=self._read, args=(name, stream), daemon=True)
                self._threads.append(thread)
                thread.start()

    def _read(self, name, stream):
        try:
            read = getattr(stream, 'read1', stream.read)
            while True:
                chunk = read(4096)
                if not chunk:
                    break
                if isinstance(chunk, str):
                    chunk = chunk.encode('utf-8', errors='replace')
                with self._lock:
                    self._counts[name] += len(chunk)
                    self._tails[name] = (self._tails[name] + chunk)[-TAIL_LIMIT:]
        except (OSError, ValueError):
            with self._lock:
                self._errors.add(name)
        finally:
            try:
                stream.close()
            except OSError:
                pass

    def finish(self, returncode, *, wait_seconds=1):
        deadline = time.monotonic() + wait_seconds
        for thread in self._threads:
            thread.join(max(0, deadline - time.monotonic()))
        with self._lock:
            text = '\n'.join(value.decode('utf-8', errors='replace') for value in self._tails.values())
            result = classify_output(text)
            if returncode == 0:
                result['code'] = 'COLLECTOR_EXIT_OK'
            result.update(returncode=returncode, output_bytes=dict(self._counts),
                          output_complete=not any(t.is_alive() for t in self._threads),
                          read_errors=sorted(self._errors))
            self._tails = {'stdout': b'', 'stderr': b''}
        return result


def launch_failure(exc):
    code = 'COLLECTOR_START_FAILED'
    if isinstance(exc, PermissionError) or getattr(exc, 'winerror', None) == 5:
        code = 'ACCESS_DENIED'
    elif isinstance(exc, FileNotFoundError) or getattr(exc, 'errno', None) == errno.ENOENT:
        code = 'INPUT_FILE_MISSING'
    return {'code': code, 'exception_types': [type(exc).__name__],
            'winerror': getattr(exc, 'winerror', None), 'errno': getattr(exc, 'errno', None),
            'locations': [], 'returncode': None, 'output_bytes': {'stdout': 0, 'stderr': 0}}


def save_diagnostic(root, execution_id, area, attempt, diagnostic):
    """Recebe somente o diagnóstico estruturado produzido acima, nunca saída bruta."""
    runtime = Path(root) / 'runtime'
    runtime.mkdir(parents=True, exist_ok=True)
    # O prefixo UUID integra a limpeza já existente das revisões manuais vencidas.
    filename = f'{execution_id}-collector-{area}-{attempt}.json'
    path = runtime / filename
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    payload = dict(diagnostic, execution_id=execution_id, area=area, attempt=attempt)
    try:
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return filename
