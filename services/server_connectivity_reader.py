"""Opt-in SQL snapshot in memory. UI lookups never open SQL or load credentials."""

from datetime import datetime, timezone
import ipaddress
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
from time import monotonic

from scripts.database.audit_server_connectivity_sources import observation_problems


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/operational-postgres-server-connectivity-read.json'
STATUS_PATH = ROOT / 'output/server_connectivity_postgres_read_status.json'
SOURCE = 'sentinel_conectividade_servidores_icmp'
REFRESH_SECONDS = 5
SNAPSHOT_TTL_SECONDS = 10
OBSERVATION_TTL_SECONDS = 300
_snapshot = {}
_loaded_at = None
_lock = threading.Lock()
_startup_lock = threading.Lock()
_worker = None
_wake = threading.Event()


def enabled():
    from services.server_observation_storage import enabled as primary_enabled
    if primary_enabled():
        return False
    if os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL':
        return False
    try:
        value = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'))
        return isinstance(value, dict) and value.get('enabled') is True
    except (OSError, ValueError):
        return False


def prepare_rows(rows, now):
    result = {}
    identities, addresses = set(), set()
    for code, identifier, address, attempted, confirmed, status, checked, duration, error in rows:
        if (not isinstance(code, str) or not code or code != code.strip().upper()
                or not isinstance(identifier, str) or not identifier or identifier != identifier.strip()):
            raise ValueError('Identidade SQL invalida.')
        address = str(ipaddress.ip_address(address))
        observation = {
            'tentativa_em': attempted.isoformat(), 'coleta_status_confirmada': confirmed,
            'coleta_status_origem': 'icmp_ping', 'coletado_em': checked.isoformat() if confirmed and checked else None,
            'erro_coleta_codigo': error,
        }
        if checked is not None:
            observation['ultima_verificacao'] = checked.isoformat()
            observation['tempo_resposta'] = duration
        if status is not None:
            observation['status'] = status
            observation['erro'] = None if status == 'online' else 'Timeout'
        if observation_problems(observation, now):
            raise ValueError('Evidencia SQL invalida.')
        key = (code, identifier, address)
        if (code, identifier) in identities or address in addresses:
            raise ValueError('Identidade SQL repetida.')
        identities.add((code, identifier))
        addresses.add(address)
        result[key] = observation
    if not result:
        raise ValueError('Snapshot SQL vazio.')
    return result


def fetch_rows():
    # Only the background refresh reaches this import and the credential store.
    from services.operational_postgres import connect_collector, _identity
    with connect_collector(read_only=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            cursor.execute("SET LOCAL statement_timeout='3s'")
            _identity(cursor)
            cursor.execute('''SELECT c.codigo_regional,c.id_origem,host(c.ip),c.tentativa_em,
                c.confirmada,c.status_ultimo_confirmado,c.ultima_confirmacao_em,
                c.duracao_ultima_verificacao_segundos,c.erro_coleta_codigo
                FROM operacional.conectividade_servidores c
                JOIN operacional.servidores s ON s.codigo_regional=c.codigo_regional
                    AND s.id_origem=c.id_origem AND s.ip=c.ip
                JOIN operacional.regionais r ON r.codigo=c.codigo_regional
                WHERE c.fonte_id=%s AND c.presente_na_captura
                    AND s.presente_no_snapshot AND s.ativo IS DISTINCT FROM FALSE
                    AND r.presente_no_cadastro''', (SOURCE,))
            return cursor.fetchall()


def _publish_status(mode, count):
    from services.server_connectivity_read_audit import snapshot as read_audit_snapshot
    from services.server_observation_storage import enabled as primary_enabled
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=str(STATUS_PATH.parent), prefix='.connectivity-read-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump({'modo': mode, 'servidores': count,
                       'leitura_postgresql_habilitada': enabled(),
                       'consultado_em_utc': datetime.now(timezone.utc).isoformat(),
                       'fallback_local_preservado': not primary_enabled(),
                       'leituras_observadas': read_audit_snapshot()}, stream)
        os.replace(temporary, STATUS_PATH)
    finally:
        try:
            os.unlink(temporary)
        except OSError:
            pass


def refresh(logger=None):
    global _snapshot, _loaded_at
    if not enabled():
        with _lock:
            _snapshot, _loaded_at = {}, None
        if STATUS_PATH.exists():
            try:
                _publish_status('desabilitado', 0)
            except Exception:
                pass
        return False
    try:
        data = prepare_rows(fetch_rows(), datetime.now(timezone.utc))
        if not enabled():
            with _lock:
                _snapshot, _loaded_at = {}, None
            return False
        with _lock:
            _snapshot, _loaded_at = data, monotonic()
        _publish_status('leitura_preparada', len(data))
        return True
    except Exception:
        with _lock:
            _snapshot, _loaded_at = {}, None
        if logger:
            logger.warning('Leitura PostgreSQL de conectividade indisponivel; fallback local preservado.')
        try:
            _publish_status('indisponivel_fallback_local', 0)
        except Exception:
            pass
        return False


def lookup(server, regional=None):
    # The default-disabled path performs no config or SQL I/O per server.
    with _lock:
        if _loaded_at is None:
            return None
    if not enabled():
        return None
    code = regional if regional is not None else server.get('regional')
    identifier = server.get('id')
    if not isinstance(code, str) or not isinstance(identifier, str):
        return None
    try:
        address = str(ipaddress.ip_address(str(server.get('ip') or '').strip()))
    except ValueError:
        return None
    with _lock:
        age = monotonic() - _loaded_at if _loaded_at is not None else None
        observation = _snapshot.get((code, identifier, address))
        if age is None or not 0 <= age <= SNAPSHOT_TTL_SECONDS or observation is None:
            return None
        observation = dict(observation)
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(observation['tentativa_em'])).total_seconds()
    return observation if 0 <= age <= OBSERVATION_TTL_SECONDS else None


def request_refresh():
    _wake.set()


def start_reader(logger=None):
    global _worker
    with _startup_lock:
        if _worker is not None and _worker.is_alive():
            return _worker
        def run():
            while True:
                refresh(logger or logging.getLogger(__name__))
                _wake.wait(REFRESH_SECONDS)
                _wake.clear()
        _worker = threading.Thread(target=run, name='server-connectivity-sql-reader', daemon=True)
        _worker.start()
        return _worker
