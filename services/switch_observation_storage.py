"""Opt-in switch-observation boundary; revision and prior state precede collection."""

from copy import deepcopy
from dataclasses import dataclass
import json
import os
from pathlib import Path

from services.switch_observation_repository import SwitchObservationError, SwitchObservationRepository

ROOT = Path(__file__).resolve().parents[1]
SOURCE_PATH = ROOT / 'output/switches_status_cache.json'
CONFIG_PATH = ROOT / 'instance/switch-observation-storage.json'
REQUIRED_PATH = ROOT / 'instance/switch-observation-sql-only.json'


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SwitchObservationError('dados_invalidos')
        result[key] = value
    return result


def enabled():
    try:
        required = REQUIRED_PATH.exists()
        if required:
            guard = json.loads(REQUIRED_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
            if (not isinstance(guard, dict) or set(guard) != {'version'}
                    or type(guard['version']) is not int or guard['version'] != 1):
                raise SwitchObservationError()
        try:
            config = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
        except FileNotFoundError:
            if required:
                raise SwitchObservationError() from None
            return False
        if not isinstance(config, dict) or config != {'backend': 'postgresql'} or not required:
            raise SwitchObservationError()
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise SwitchObservationError()
    except (OSError, ValueError, RecursionError):
        raise SwitchObservationError() from None
    return True


def _canonical(path):
    selected = Path(path).resolve()
    if selected != SOURCE_PATH.resolve():
        raise SwitchObservationError('conflito')
    return selected


def read(path=SOURCE_PATH):
    if not enabled():
        raise SwitchObservationError('conflito')
    _canonical(path)
    return SwitchObservationRepository().read_published()


def read_projection():
    if not enabled():
        raise SwitchObservationError('conflito')
    from flask import g, has_request_context
    key = '_sentinel_switch_primary_projection'
    cached = getattr(g, key, None) if has_request_context() else None
    if cached is None:
        cached = SwitchObservationRepository().read_projection()
        if has_request_context():
            setattr(g, key, cached)
    return deepcopy(cached)


def _invalidate_projection():
    from flask import g, has_request_context
    if has_request_context():
        g.pop('_sentinel_switch_primary_projection', None)


def create_local(name, record, *, expected_revision):
    if not enabled():
        raise SwitchObservationError('conflito')
    _invalidate_projection()
    return SwitchObservationRepository().create_local(name, record, expected_revision=expected_revision)


def remove_local(name, *, expected_revision):
    if not enabled():
        raise SwitchObservationError('conflito')
    _invalidate_projection()
    return SwitchObservationRepository().remove_local(name, expected_revision=expected_revision)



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
    snapshot = SwitchObservationRepository().read() if primary else None
    return Publication(source, primary, snapshot.revision if snapshot else None,
                       deepcopy(snapshot.payload) if snapshot else None)


def publish(path, payload, publication, *, full_inventory):
    if not isinstance(publication, Publication) or publication.consumed or type(full_inventory) is not bool:
        raise SwitchObservationError('conflito')
    publication.consumed = True
    if enabled() != publication.primary or Path(path).resolve() != publication.source:
        raise SwitchObservationError('conflito')
    if not publication.primary:
        raise SwitchObservationError('conflito')
    _canonical(path)
    repo = SwitchObservationRepository()
    _invalidate_projection()
    if full_inventory:
        return repo.publish(payload, expected_revision=publication.revision, full_inventory=True)
    return repo.publish_partial(payload, expected_payload=publication.previous)
