"""Explicit SQL-only native connectivity boundary; never reads retired observations."""

from copy import deepcopy
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import ipaddress
import json
import os
from pathlib import Path

from services.server_observation_repository import ServerObservationError, ServerObservationRepository, _name

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/server-observation-storage.json'
REQUIRED_PATH = ROOT / 'instance/server-observation-sql-only.json'
_batch = ContextVar('server_observation_batch', default=None)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ServerObservationError()
        result[key] = value
    return result


def enabled():
    try:
        required = REQUIRED_PATH.exists()
        if required:
            guard = json.loads(REQUIRED_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
            if (not isinstance(guard, dict) or set(guard) != {'version'}
                    or type(guard['version']) is not int or guard['version'] != 1):
                raise ServerObservationError()
        try:
            config = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
        except FileNotFoundError:
            if required:
                raise ServerObservationError() from None
            return False
        if config != {'backend': 'postgresql'} or not required:
            raise ServerObservationError()
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise ServerObservationError()
    except (OSError, ValueError, RecursionError):
        raise ServerObservationError() from None
    return True


def _address(value):
    try:
        return str(ipaddress.ip_address(str(value).strip()))
    except ValueError:
        raise ServerObservationError('dados_invalidos') from None


def display_enabled():
    """Keep one source selection for the same read-only HTTP request or batch."""
    from flask import has_request_context
    from services.http_read_snapshot import read_once
    if has_request_context():
        return read_once('_sentinel_server_observation_mode',
                         (ROOT, CONFIG_PATH, REQUIRED_PATH, os.environ.get('COMPUTERNAME'),
                          os.environ.get('SENTINEL_RUNTIME_MODE')), enabled)
    batch = _batch.get()
    if batch is None:
        return enabled()
    if 'enabled' not in batch:
        batch['enabled'] = enabled()
    return batch['enabled']


def _bound_snapshot(*, fresh=False):
    from flask import has_request_context
    from services.http_read_snapshot import read_once
    def load():
        if not (enabled() if fresh else display_enabled()):
            raise ServerObservationError('conflito')
        return ServerObservationRepository().read_bound()
    batch = _batch.get()
    if has_request_context():
        return read_once('_sentinel_server_observation_bound', (ROOT, CONFIG_PATH, REQUIRED_PATH),
                         load, fresh=fresh)
    cached = None if fresh else (batch.get('snapshot') if batch is not None else None)
    if cached is None:
        cached = load()
        if batch is not None:
            batch['snapshot'] = cached
    return cached


def bound(*, fresh=False):
    return deepcopy(_bound_snapshot(fresh=fresh))


def lookup(server, regional=None):
    try:
        address = _address(server.get('ip'))
    except ServerObservationError:
        return None
    snapshot, _, targets = _bound_snapshot()
    code = regional if regional is not None else server.get('regional')
    matches = [target for target in targets if target[1:] == (server.get('id'), address)
               and (code is None or target[0] == code)]
    if len(matches) != 1:
        return None
    return deepcopy(snapshot.payload.get(_name(address)))


def read_address(address):
    snapshot, _, targets = _bound_snapshot()
    address = _address(address)
    if not any(target[2] == address for target in targets):
        return None
    return deepcopy(snapshot.payload.get(_name(address)))


@dataclass(repr=False)
class Publication:
    target: tuple
    catalog_revision: int
    previous: object
    consumed: bool = False


def begin(address):
    address = _address(address)
    snapshot, revision, targets = bound(fresh=True)
    matches = [target for target in targets if target[2] == address]
    if len(matches) != 1:
        raise ServerObservationError('conflito')
    return Publication(matches[0], revision, deepcopy(snapshot.payload.get(_name(address))))


def publish(publication, observation):
    if not isinstance(publication, Publication) or publication.consumed or not enabled():
        raise ServerObservationError('conflito')
    publication.consumed = True
    result = ServerObservationRepository().publish(publication.target, observation,
        expected_previous=publication.previous, expected_catalog_revision=publication.catalog_revision)
    invalidate()
    return deepcopy(result.payload[_name(publication.target[2])])


def invalidate():
    from flask import g, has_request_context
    if has_request_context():
        g.pop('_sentinel_server_observation_bound', None)
        g.pop('_sentinel_server_observation_mode', None)
    if _batch.get() is not None:
        _batch.get().clear()


@contextmanager
def batch():
    if _batch.get() is not None:
        yield
        return
    token = _batch.set({})
    try:
        yield
    finally:
        _batch.reset(token)
