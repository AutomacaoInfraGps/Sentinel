"""Shared ICMP observations. Readers never contact equipment or load credentials."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from hashlib import sha256
import ipaddress
import json
import os
from pathlib import Path
import tempfile
from time import monotonic

from core.secret_store import _InterprocessFileLock
from services.server_connectivity_signal import request_sync
from services import server_connectivity_reader
from services import server_connectivity_read_audit
from services import server_observation_storage as observation_storage
from services.server_observation_repository import ServerObservationError
from services.request_timing import timed_stage


ROOT = Path(__file__).resolve().parents[1] / 'output' / 'server_connectivity'
POOL = ThreadPoolExecutor(max_workers=5, thread_name_prefix='server-ping')
REUSE_SECONDS = 30
POLL_SECONDS = 30
FIELDS = ('status', 'tempo_resposta', 'erro', 'ultima_verificacao', 'coletado_em',
          'coleta_status_confirmada', 'coleta_status_origem', 'erro_coleta_codigo')


def _path(ip):
    address = str(ipaddress.ip_address(str(ip).strip()))
    return ROOT / (sha256(address.encode('ascii')).hexdigest() + '.json')


def _read(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            return None
        stamp = datetime.fromisoformat(data['tentativa_em'])
        if stamp.tzinfo is None or stamp > datetime.now(timezone.utc):
            return None
        if type(data.get('coleta_status_confirmada')) is not bool:
            return None
        if data.get('coleta_status_origem') != 'icmp_ping':
            return None
        if 'status' in data and data['status'] not in ('online', 'offline'):
            return None
        for field in ('ultima_verificacao', 'coletado_em'):
            if data.get(field) is not None:
                checked = datetime.fromisoformat(data[field])
                if checked.tzinfo is None:
                    return None
        if data['coleta_status_confirmada'] and not data.get('coletado_em'):
            return None
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _write(path, data):
    if (len(path.stem) == 64 and path.suffix == '.json' and observation_storage.enabled()):
        raise ServerObservationError('conflito')
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.ping-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_observation(ip):
    if observation_storage.enabled():
        return observation_storage.read_address(ip)
    try:
        return _read(_path(ip))
    except ValueError:
        return None


def _collect(ip, max_age=REUSE_SECONDS, requested_at=None, notify=True):
    from vm_manager import verificar_vm_online

    path = _path(ip)
    # Recheck after locking: concurrent callers share even an unsuccessful attempt.
    with _InterprocessFileLock(path.with_suffix('.lock'), timeout=30):
        primary = observation_storage.enabled()
        publication = observation_storage.begin(ip) if primary else None
        previous = publication.previous if primary else _read(path)
        if previous:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(previous['tentativa_em'])).total_seconds()
            if age < max_age or (requested_at and datetime.fromisoformat(previous['tentativa_em']) >= requested_at):
                return previous
        evidence = {}
        started = monotonic()
        online = verificar_vm_online(str(ip).strip(), evidencia=evidence)
        observation = {
            'tentativa_em': datetime.now(timezone.utc).isoformat(),
            **evidence,
        }
        if evidence.get('coleta_status_confirmada') is True:
            observation.update(
                status='online' if online else 'offline',
                tempo_resposta=round(monotonic() - started, 2),
                erro=None if online else 'Timeout',
                ultima_verificacao=evidence['coletado_em'],
            )
        elif previous:
            # A failed probe must not erase the last confirmed observation.
            for field in ('status', 'tempo_resposta', 'erro', 'ultima_verificacao'):
                if field in previous:
                    observation[field] = previous[field]
        if observation_storage.enabled() != primary:
            raise ServerObservationError('conflito')
        if primary:
            observation = observation_storage.publish(publication, observation)
        else:
            _write(path, observation)
            if notify:
                request_sync()
        return observation


def submit(ip, *, max_age=REUSE_SECONDS, notify=True):
    return POOL.submit(_collect, ip, max_age, datetime.now(timezone.utc), notify)


def collect(ip):
    result = submit(ip).result()
    observation_storage.invalidate()
    return result


def poll_catalog(catalog_path):
    """One automatic cycle, independent of map visits and daily checklists."""
    ROOT.mkdir(parents=True, exist_ok=True)
    with _InterprocessFileLock(ROOT / '_monitor.lock', timeout=.1):
        status_path = ROOT / '_monitor_status.json'
        try:
            last = json.loads(status_path.read_text(encoding='utf-8'))
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(last['iniciado_em_utc'])).total_seconds()
            if last.get('modo') == 'concluido' and 0 <= age < POLL_SECONDS:
                return last
        except (OSError, ValueError, KeyError, TypeError):
            pass
        from services import regional_structure_storage as storage
        source = storage.capture_connectivity_source(catalog_path)
        catalog = json.loads(source.content.decode('utf-8-sig'))
        if not isinstance(catalog, dict) or not isinstance(catalog.get('regionais'), dict):
            raise ValueError('Cadastro de servidores invalido')
        targets = set()
        invalid = 0
        for regional in catalog['regionais'].values():
            if not isinstance(regional, dict) or not isinstance(regional.get('servidores', []), list):
                raise ValueError('Lista de servidores invalida')
            for server in regional.get('servidores', []):
                if not isinstance(server, dict):
                    invalid += 1
                    continue
                if server.get('ativo') is False:
                    continue
                try:
                    targets.add(str(ipaddress.ip_address(str(server.get('ip') or '').strip())))
                except ValueError:
                    invalid += 1
        if not storage.connectivity_source_unchanged(catalog_path, source):
            raise ValueError('Cadastro mudou antes da coleta de conectividade')
        del catalog
        started = monotonic()
        status = {
            'modo': 'coletando', 'automatico': True,
            'iniciado_em_utc': datetime.now(timezone.utc).isoformat(),
            'intervalo_alvo_segundos': POLL_SECONDS, 'limite_paralelo_por_processo': 5,
            'alvos': len(targets), 'alvos_invalidos': invalid,
            'concluidos': 0, 'confirmados': 0, 'inconclusivos': 0,
        }
        _write(status_path, status)
        # Refresh old samples but share a probe already running when requested.
        jobs = [submit(ip, max_age=0, notify=False) for ip in sorted(targets)]
        for job in as_completed(jobs):
            try:
                observation = job.result()
                confirmed = observation.get('coleta_status_confirmada') is True
            except Exception:
                confirmed = False
            status['concluidos'] += 1
            status['confirmados' if confirmed else 'inconclusivos'] += 1
        status.update(
            modo='concluido', concluido_em_utc=datetime.now(timezone.utc).isoformat(),
            duracao_segundos=round(monotonic() - started, 2),
        )
        _write(status_path, status)
        if not observation_storage.enabled():
            request_sync()
        return status


def _prefer_newer_observation(local, database):
    if database is None:
        return local
    if local is None:
        return database
    try:
        database_attempt = datetime.fromisoformat(database['tentativa_em'])
        local_attempt = datetime.fromisoformat(local['tentativa_em'])
        if database_attempt < local_attempt:
            return local
        if database_attempt == local_attempt:
            evidence_fields = ('status', 'tempo_resposta', 'coleta_status_confirmada',
                               'coleta_status_origem', 'erro_coleta_codigo')
            if any(database.get(field) != local.get(field) for field in evidence_fields):
                return local
            for field in ('ultima_verificacao', 'coletado_em'):
                before, after = local.get(field), database.get(field)
                if bool(before) != bool(after) or (before and datetime.fromisoformat(before) != datetime.fromisoformat(after)):
                    return local
            return database
        local_confirmed = local.get('ultima_verificacao')
        database_confirmed = database.get('ultima_verificacao')
        if local_confirmed:
            if not database_confirmed or datetime.fromisoformat(database_confirmed) < datetime.fromisoformat(local_confirmed):
                return local
            if (datetime.fromisoformat(database_confirmed) == datetime.fromisoformat(local_confirmed)
                    and (database.get('status'), database.get('tempo_resposta')) !=
                    (local.get('status'), local.get('tempo_resposta'))):
                return local
        return database
    except (TypeError, ValueError, KeyError):
        return local


@timed_stage('connectivity_projection')
def project(server, *, regional=None, audit_surface=None):
    """Overlay observations, preserving identity, maintenance and legacy fallback."""
    item = dict(server)
    primary = observation_storage.display_enabled()
    if primary:
        database = observation_storage.lookup(item, regional)
        observation = database
        # Catalog status is not a substitute for absent primary evidence.
        for field in ('tentativa_conectividade_em', 'tentativa_em', 'conectividade_desatualizada'):
            item.pop(field, None)
        for field in FIELDS:
            if field != 'status':
                item.pop(field, None)
    else:
        local = read_observation(item.get('ip'))
        database = server_connectivity_reader.lookup(item, regional)
        observation = _prefer_newer_observation(local, database)
    if not observation:
        if primary:
            protected = item.get('ativo') is False or item.get('em_manutencao') is True or str(item.get('status')).lower() in {
                'maintenance', 'inativo', 'inactive', 'disabled'}
            if not protected:
                item['status'] = 'unknown'
            item.update(coleta_status_confirmada=False, conectividade_desatualizada=True,
                        erro='Sem observacao SQL de conectividade para este vinculo')
            server_connectivity_read_audit.record('postgresql', surface=audit_surface, status_preserved=protected)
            return item
        server_connectivity_read_audit.record('cadastro', surface=audit_surface)
        return item
    previous = item.get('ultima_verificacao')
    observed = observation.get('ultima_verificacao')
    if not primary and previous and observed:
        try:
            before = datetime.fromisoformat(str(previous))
            after = datetime.fromisoformat(observed)
            if before.tzinfo is None:
                before = before.astimezone()
            if before > after:
                server_connectivity_read_audit.record('cadastro', surface=audit_surface)
                return item
        except (TypeError, ValueError):
            server_connectivity_read_audit.record('cadastro', surface=audit_surface)
            return item
    protected = item.get('ativo') is False or item.get('em_manutencao') is True or str(item.get('status')).lower() in {
        'maintenance', 'inativo', 'inactive', 'disabled',
    }
    if primary and 'status' not in observation and not protected:
        item['status'] = 'unknown'
    for field in FIELDS:
        if field in observation and not (protected and field == 'status'):
            item[field] = observation[field]
    if observation.get('coleta_status_confirmada') is not True:
        item.setdefault('tempo_resposta', None)
        item['erro'] = 'Coleta de conectividade nao confirmada'
    item['tentativa_conectividade_em'] = observation['tentativa_em']
    item['conectividade_desatualizada'] = (
        observation.get('coleta_status_confirmada') is not True or not observed or
        (datetime.now(timezone.utc) - datetime.fromisoformat(observed)).total_seconds() > 300
    )
    server_connectivity_read_audit.record(
        'postgresql' if observation is database else 'cache_local',
        surface=audit_surface, status_preserved=protected)
    return item


def verificar_online(ip, evidencia=None):
    """Checklist adapter. Reuses only short-lived observations, never hardware."""
    observation = collect(ip)
    if evidencia is not None:
        evidencia.clear()
        evidencia.update({field: observation.get(field) for field in (
            'coleta_status_confirmada', 'coletado_em', 'coleta_status_origem', 'erro_coleta_codigo',
            'tempo_resposta', 'ultima_verificacao',
        )})
    return observation.get('coleta_status_confirmada') is True and observation.get('status') == 'online'


def project_many(servers, *, regional=None, audit_surface=None):
    with observation_storage.batch():
        return [project(server, regional=regional or server.get('regional'), audit_surface=audit_surface)
                for server in servers]
