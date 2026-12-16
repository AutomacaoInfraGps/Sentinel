"""Opt-in observed-admin boundary; revision and prior state precede collection."""

from copy import deepcopy
from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile

from services.admin_observation_repository import AdminObservationError, AdminObservationRepository

ROOT = Path(__file__).resolve().parents[1]
SOURCE_PATH = ROOT / 'output/dashboard_admins_cache.json'
CONFIG_PATH = ROOT / 'instance/admin-observation-storage.json'
REQUIRED_PATH = ROOT / 'instance/admin-observation-sql-only.json'


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise AdminObservationError('dados_invalidos')
        result[key] = value
    return result


def enabled():
    try:
        required = REQUIRED_PATH.exists()
        if required:
            guard = json.loads(REQUIRED_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
            if (not isinstance(guard, dict) or set(guard) != {'version'}
                    or type(guard['version']) is not int or guard['version'] != 1):
                raise AdminObservationError()
        try:
            config = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
        except FileNotFoundError:
            if required:
                raise AdminObservationError() from None
            return False
        if not isinstance(config, dict) or config != {'backend': 'postgresql'} or not required:
            raise AdminObservationError()
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise AdminObservationError()
    except (OSError, ValueError, RecursionError):
        raise AdminObservationError() from None
    return True


def _canonical(path):
    selected = Path(path).resolve()
    if selected != SOURCE_PATH.resolve():
        raise AdminObservationError('conflito')
    return selected


def read(path=SOURCE_PATH):
    if not enabled():
        raise AdminObservationError('conflito')
    _canonical(path)
    return AdminObservationRepository().read_published()


def primary_counts(payload):
    from services.admin_observation_repository import validate_report
    payload = validate_report(payload)
    devices = payload['dispositivos']
    return {'dispositivos': len(devices),
            'contas_observadas': sum(len(device['admins']) for device in devices.values()),
            'eventos': len(payload.get('admin_eventos', [])),
            'consultas_validas_declaradas': sum(device.get('consulta_valida') is True for device in devices.values()),
            'consultas_invalidas_declaradas': sum(device.get('consulta_valida') is False for device in devices.values()),
            'consultas_sem_confirmacao': sum(device.get('consulta_valida') is None for device in devices.values())}


@dataclass(repr=False)
class Publication:
    source: Path
    primary: bool
    revision: object = None
    previous: object = None
    consumed: bool = False


def begin(path=SOURCE_PATH):
    primary = enabled()
    source = _canonical(path) if primary else Path(path).resolve()
    # Reconciliation must use the same version that the final CAS will replace.
    snapshot = AdminObservationRepository().read() if primary else None
    return Publication(source, primary, snapshot.revision if snapshot else None,
                       deepcopy(snapshot.payload) if snapshot else None)


def publish(path, payload, publication):
    if not isinstance(publication, Publication) or publication.consumed:
        raise AdminObservationError('conflito')
    publication.consumed = True
    if enabled() != publication.primary or Path(path).resolve() != publication.source:
        raise AdminObservationError('conflito')
    if publication.primary:
        _canonical(path)
        return AdminObservationRepository().save(payload, expected_revision=publication.revision)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=publication.source.parent,
                prefix='.' + publication.source.name + '.', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, indent=2, default=str)
            stream.flush()
            os.fsync(stream.fileno())
        if enabled():
            raise AdminObservationError('conflito')
        os.replace(temporary, publication.source)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
