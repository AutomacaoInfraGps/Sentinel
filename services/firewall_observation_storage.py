"""Opt-in firewall-observation boundary; revision and prior state precede collection."""

from copy import deepcopy
from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile

from services.firewall_observation_repository import FirewallObservationError, FirewallObservationRepository

ROOT = Path(__file__).resolve().parents[1]
SOURCE_PATH = ROOT / 'output/dashboard_firewalls_cache.json'
CONFIG_PATH = ROOT / 'instance/firewall-observation-storage.json'
REQUIRED_PATH = ROOT / 'instance/firewall-observation-sql-only.json'


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise FirewallObservationError('dados_invalidos')
        result[key] = value
    return result


def enabled():
    try:
        required = REQUIRED_PATH.exists()
        if required:
            guard = json.loads(REQUIRED_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
            if (not isinstance(guard, dict) or set(guard) != {'version'}
                    or type(guard['version']) is not int or guard['version'] != 1):
                raise FirewallObservationError()
        try:
            config = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
        except FileNotFoundError:
            if required:
                raise FirewallObservationError() from None
            return False
        if not isinstance(config, dict) or config != {'backend': 'postgresql'} or not required:
            raise FirewallObservationError()
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise FirewallObservationError()
    except (OSError, ValueError, RecursionError):
        raise FirewallObservationError() from None
    return True


def _canonical(path):
    selected = Path(path).resolve()
    if selected != SOURCE_PATH.resolve():
        raise FirewallObservationError('conflito')
    return selected


def read(path=SOURCE_PATH):
    if not enabled():
        raise FirewallObservationError('conflito')
    _canonical(path)
    from services.http_read_snapshot import read_once
    from services.request_timing import timed_stage
    value = read_once('_firewall_published_snapshot', (SOURCE_PATH, CONFIG_PATH, REQUIRED_PATH),
                      timed_stage('firewall_snapshot')(FirewallObservationRepository().read_published))
    return deepcopy(value)


def primary_counts(payload):
    records = [item for items in payload['firewalls_por_regional'].values() for item in items]
    return {'firewalls': len(records), 'licencas': sum(len(item.get('licencas') or []) for item in records)}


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
    snapshot = FirewallObservationRepository().read() if primary else None
    return Publication(source, primary, snapshot.revision if snapshot else None,
                       deepcopy(snapshot.payload) if snapshot else None)


def publish(path, payload, publication):
    if not isinstance(publication, Publication) or publication.consumed:
        raise FirewallObservationError('conflito')
    publication.consumed = True
    if enabled() != publication.primary or Path(path).resolve() != publication.source:
        raise FirewallObservationError('conflito')
    if publication.primary:
        _canonical(path)
        from services.http_read_snapshot import invalidate
        invalidate('_firewall_published_snapshot')
        try:
            return FirewallObservationRepository().save(payload, expected_revision=publication.revision)
        finally:
            invalidate('_firewall_published_snapshot')
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=publication.source.parent,
                prefix='.' + publication.source.name + '.', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, indent=2, default=str)
            stream.flush()
            os.fsync(stream.fileno())
        if enabled():
            raise FirewallObservationError('conflito')
        os.replace(temporary, publication.source)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
