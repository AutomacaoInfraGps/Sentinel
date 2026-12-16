"""Opt-in PostgreSQL mirror of existing ICMP files; never starts an equipment probe."""

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
from time import monotonic

from core.secret_store import _InterprocessFileLock
from scripts.database.capture_server_connectivity import SOURCE, _encode, capture_current, summary
from scripts.database.import_server_connectivity import build_catalog
from scripts.database.import_firewall_cache import ImportErrorSafe
from scripts.database.sync_server_connectivity import write_catalog
from services.operational_postgres import PROJECT_ROOT, _safe_warning, connect_collector, shadow_enabled
from services.server_connectivity_signal import WAKE_EVENT, read_request_token
from services.server_connectivity_reader import request_refresh

CONFIG_PATH = PROJECT_ROOT / 'instance/operational-postgres-server-connectivity-shadow.json'
PUBLICATION_PATH = PROJECT_ROOT / 'output/server_connectivity_postgres_sync_status.json'
LOCK_PATH = PROJECT_ROOT / 'instance/server-connectivity-shadow.lock'
POLL_SECONDS = 30
WATCH_SECONDS = 1
_worker = None
_worker_lock = threading.Lock()


def automatic_enabled():
    from services.server_observation_storage import enabled
    if enabled():
        return False
    return os.environ.get('COMPUTERNAME', '').upper() == 'RIGEL' and shadow_enabled(CONFIG_PATH)


def read_current_catalog(captured_at=None):
    return build_catalog(_encode(capture_current(PROJECT_ROOT, now=captured_at)))


def _recent_success():
    try:
        status = json.loads(PUBLICATION_PATH.read_text(encoding='utf-8'))
        if (status.get('fonte') != SOURCE or status.get('version') != 1
                or status.get('modo') not in ('sincronizado', 'ja_sincronizado')
                or status.get('sincronizacao_automatica_conectividade') is not True):
            return False
        stamp = datetime.fromisoformat(status['confirmado_em_utc'])
        return stamp.utcoffset() is not None and 0 <= (datetime.now(timezone.utc) - stamp).total_seconds() < POLL_SECONDS
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False


def save_status(catalog, mode, path=None, *, request_token=None):
    path = Path(path or PUBLICATION_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    status = {**summary(catalog.payload), 'modo': mode, 'postgresql_acessado': True,
              'vinculos_sql_conferidos': True, 'sincronizacao_automatica_conectividade': True,
              'confirmado_em_utc': datetime.now(timezone.utc).isoformat()}
    if request_token is not None:
        status['solicitacao_processada'] = request_token
    fd, temporary = tempfile.mkstemp(dir=str(path.parent), prefix='.server-connectivity-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(status, stream, ensure_ascii=True, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _request_pending(token):
    if token is None:
        return False
    try:
        status = json.loads(PUBLICATION_PATH.read_text(encoding='utf-8'))
        return status.get('solicitacao_processada') != token
    except (OSError, ValueError, TypeError, AttributeError):
        return True


def poll_server_connectivity(logger):
    if not automatic_enabled():
        return False
    try:
        with _InterprocessFileLock(LOCK_PATH, timeout=0.25):
            if not automatic_enabled():
                return False
            request_token = read_request_token()
            if _recent_success() and not _request_pending(request_token):
                return True
            catalog = read_current_catalog()
            if not automatic_enabled():
                return False
            with connect_collector() as connection:
                mode = write_catalog(connection, catalog)
                if not automatic_enabled():
                    raise ImportErrorSafe('Espelhamento de conectividade desabilitado antes de confirmar transacao.')
            save_status(catalog, mode, request_token=request_token)
            request_refresh()
        return True
    except Exception as exc:
        _safe_warning(logger, 'falha_sincronizacao_conectividade_servidores', exc)
        return False


def start_server_connectivity_sync_worker(logger=None):
    global _worker
    logger = logger or logging.getLogger(__name__)
    with _worker_lock:
        if _worker is not None and _worker.is_alive():
            return _worker

        def run():
            retry_after = 0
            while True:
                if monotonic() >= retry_after:
                    success = poll_server_connectivity(logger)
                    retry_after = 0 if success else monotonic() + POLL_SECONDS
                # Cross-process notifications use the file; in-process ones wake immediately.
                WAKE_EVENT.wait(WATCH_SECONDS)
                WAKE_EVENT.clear()

        _worker = threading.Thread(target=run, name='sentinel-server-connectivity-shadow', daemon=True)
        _worker.start()
        return _worker
