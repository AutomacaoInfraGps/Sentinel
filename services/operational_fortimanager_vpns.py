"""Opt-in mirror of the existing FortiManager VPN cache; never invokes a collector."""

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import tempfile
import threading

from core.secret_store import _InterprocessFileLock
from scripts.database.capture_fortimanager_vpns import summary
from scripts.database.import_firewall_cache import ImportErrorSafe
from scripts.database.sync_fortimanager_vpns import read_current_catalog, write_catalog
from services.operational_postgres import PROJECT_ROOT, _safe_warning, connect_collector, shadow_enabled

CONFIG_PATH = PROJECT_ROOT / 'instance/operational-postgres-fortimanager-vpns-shadow.json'
PUBLICATION_PATH = PROJECT_ROOT / 'output/fortimanager_vpns_postgres_sync_status.json'
LOCK_PATH = PROJECT_ROOT / 'instance/fortimanager-vpns-shadow.lock'
POLL_SECONDS = 30
_worker = None
_worker_lock = threading.Lock()
_last_key = None


def automatic_enabled():
    if os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL':
        return False
    from services import vpn_observation_storage
    if vpn_observation_storage.enabled():
        return False
    return shadow_enabled(CONFIG_PATH)


def save_status(catalog, mode, path=None):
    path = Path(path or PUBLICATION_PATH)
    status = {**summary(catalog.payload), 'modo': mode, 'postgresql_acessado': True,
              'vinculos_sql_conferidos': True, 'sincronizacao_automatica_vpns': True,
              'coletado_em': catalog.payload['vpns'][0]['coletado_em'],
              'confirmado_em_utc': datetime.now(timezone.utc).isoformat()}
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=str(path.parent), prefix='.fm-vpns-', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump(status, stream, ensure_ascii=True, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def poll_fortimanager_vpns(logger):
    global _last_key
    if not automatic_enabled():
        _last_key = None
        return False
    try:
        with _InterprocessFileLock(LOCK_PATH, timeout=0.25):
            if not automatic_enabled():
                _last_key = None
                return False
            catalog = read_current_catalog()
            # Global cache hashes change for unrelated groups; only VPN evidence and scope matter.
            key = (catalog.payload['sha256_projecao'], tuple(catalog.payload['regionais_no_catalogo']))
            if key == _last_key:
                return True
            if not automatic_enabled():
                return False
            with connect_collector() as connection:
                mode = write_catalog(connection, catalog)
                if not automatic_enabled():
                    raise ImportErrorSafe('Espelhamento VPN desabilitado antes de confirmar transacao.')
            save_status(catalog, mode)
            _last_key = key
        return True
    except Exception as error:
        _safe_warning(logger, 'falha_sincronizacao_vpns_fortimanager', error)
        return False


def start_fortimanager_vpn_sync_worker(logger=None):
    global _worker
    if os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL':
        return None
    logger = logger or logging.getLogger(__name__)
    with _worker_lock:
        if _worker is not None and _worker.is_alive():
            return _worker

        def run():
            while True:
                poll_fortimanager_vpns(logger)
                threading.Event().wait(POLL_SECONDS)

        _worker = threading.Thread(target=run, name='sentinel-fortimanager-vpns-shadow', daemon=True)
        _worker.start()
        return _worker
