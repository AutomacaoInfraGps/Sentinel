"""Opt-in regional permission authority; request-local snapshots, no SQL fallback."""

from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
from functools import wraps
import json
import os
from pathlib import Path
import stat
from time import monotonic

from services.regional_access_repository import RegionalAccessError, RegionalAccessRepository

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT/'instance/regional-access-storage.json'
REQUIRED_PATH = ROOT/'instance/regional-access-sql-only.json'
FILES = {'regional_access_mappings.json': 'mappings',
         'regional_access_discovered.json': 'discovered',
         'regional_access_audit.json': 'audit'}
_current = ContextVar('regional_access_sql_document', default=None)
_ABSENT = object()


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise RegionalAccessError('dados_invalidos')
        result[key] = value
    return result


def _config(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return _ABSENT
    if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
        raise RegionalAccessError()
    with path.open('rb') as stream:
        raw = stream.read(4097)
    if not raw or len(raw) > 4096:
        raise RegionalAccessError()
    return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique)


def enabled():
    try:
        guard, config = _config(REQUIRED_PATH), _config(CONFIG_PATH)
        if guard is _ABSENT and config is _ABSENT:
            return False
        if (not isinstance(guard, dict) or set(guard) != {'version'} or
                type(guard['version']) is not int or guard['version'] != 1 or
                config != {'backend': 'postgresql'}):
            raise RegionalAccessError()
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL' or
                os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise RegionalAccessError()
    except (OSError, ValueError, RecursionError):
        raise RegionalAccessError() from None
    return True


@dataclass(repr=False)
class Document:
    payload: dict
    write: bool


def _http_cache():
    try:
        from flask import g, has_request_context, request
    except ImportError:
        return None
    if not has_request_context():
        return None
    identity = request._get_current_object()
    source = (ROOT, CONFIG_PATH, REQUIRED_PATH)
    cache = getattr(g, '_regional_permissions_snapshot', None)
    # g may survive multiple requests when an outer app context is present.
    # Include the real request object, never just the user or application.
    if cache is None or cache['request'] is not identity or cache['source'] != source:
        cache = g._regional_permissions_snapshot = {'request': identity, 'source': source, 'snapshot': None}
    return cache


def _read_snapshot(repo, *, write):
    cache = _http_cache()
    if cache is not None:
        if write:
            cache['snapshot'] = None
        elif cache['snapshot'] is not None:
            return cache['snapshot']
    started = monotonic()
    try:
        snapshot = repo.read()
    finally:
        if cache is not None:
            from flask import g
            stages = getattr(g, 'response_stage_ms', None)
            if stages is None:
                stages = g.response_stage_ms = {}
            stages['regional_access_sql'] = stages.get('regional_access_sql', 0) + (monotonic()-started)*1000
    if cache is not None and not write:
        cache['snapshot'] = snapshot
    return snapshot


@contextmanager
def operation(*, write=False):
    active = _current.get()
    if active is not None:
        if write and not active.write:
            raise RegionalAccessError('conflito')
        yield active
        return
    if not enabled():
        yield None
        return
    repo = RegionalAccessRepository()
    snapshot = _read_snapshot(repo, write=write)
    original = deepcopy(snapshot.payload)
    document = Document(deepcopy(original), write)
    token = _current.set(document)
    try:
        yield document
        if document.payload != original:
            if not write:
                raise RegionalAccessError('conflito')
            repo.save(document.payload, expected_revision=snapshot.revision)
    finally:
        _current.reset(token)
        if write:
            cache = _http_cache()
            if cache is not None:
                cache['snapshot'] = None


def scoped(function=None, *, write=False, require_transaction=False):
    def decorate(target):
        @wraps(target)
        def call(*args, **kwargs):
            if require_transaction and _current.get() is None and enabled():
                # Administrative writes must include their audit in the same
                # outer change_group_mapping operation.
                raise RegionalAccessError('conflito')
            with operation(write=write):
                return target(*args, **kwargs)
        return call
    return decorate(function) if function else decorate


def selected():
    return _current.get() is not None or enabled()


def _part(path):
    path = Path(path)
    expected = ROOT/'output'/path.name
    if path.name not in FILES or path.resolve() != expected.resolve():
        raise RegionalAccessError('conflito')
    return FILES[path.name]


def read_part(path):
    part = _part(path)
    with operation() as document:
        if document is None:
            raise RegionalAccessError('conflito')
        return deepcopy(document.payload[part])


def stage_part(path, payload):
    part = _part(path)
    document = _current.get()
    if document is None or not document.write:
        raise RegionalAccessError('conflito')
    document.payload[part] = deepcopy(payload)


def base_mapping():
    with operation() as document:
        if document is None:
            raise RegionalAccessError('conflito')
        return deepcopy(document.payload['base'])
