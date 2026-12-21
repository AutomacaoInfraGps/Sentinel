"""Credential-free, durable wake-up signal; never connects to SQL or equipment."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-server-connectivity-shadow.json'
REQUEST_PATH = ROOT / 'instance/server-connectivity-sync-request.json'
WAKE_EVENT = threading.Event()


def read_request_token():
    try:
        value = json.loads(REQUEST_PATH.read_text(encoding='utf-8'))
        token = value.get('token')
        if (value.get('version') == 1 and isinstance(token, str) and len(token) == 32
                and all(character in '0123456789abcdef' for character in token)):
            return token
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def request_sync():
    """Persist only a random notification; cache publication must happen first."""
    temporary = None
    try:
        from services.server_observation_storage import enabled as primary_enabled
        if primary_enabled():
            return False
        if os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL':
            return False
        config = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'))
        if not isinstance(config, dict) or config.get('enabled') is not True:
            return False
        REQUEST_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=str(REQUEST_PATH.parent), prefix='.connectivity-request-', suffix='.tmp')
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump({'version': 1, 'token': uuid4().hex,
                       'requested_at_utc': datetime.now(timezone.utc).isoformat()}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, REQUEST_PATH)
        return True
    except Exception:
        # Never turn a notification failure into an ICMP or button failure.
        return False
    finally:
        WAKE_EVENT.set()
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass
