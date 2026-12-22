"""Opt-in primary VPN group; other groups remain in their existing shared file."""

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path

from services.vpn_observation_repository import VPNObservationError, VPNObservationRepository, _key

ROOT = Path(__file__).resolve().parents[1]
SOURCE_PATH = ROOT / 'output/sentinel_operational_state.json'
CONFIG_PATH = ROOT / 'instance/vpn-observation-storage.json'
REQUIRED_PATH = ROOT / 'instance/vpn-observation-sql-only.json'


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise VPNObservationError('dados_invalidos')
        result[key] = value
    return result


def enabled():
    try:
        required = REQUIRED_PATH.exists()
        if required:
            guard = json.loads(REQUIRED_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
            if not isinstance(guard, dict) or set(guard) != {'version'} or type(guard['version']) is not int or guard['version'] != 1:
                raise VPNObservationError()
        try:
            config = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
        except FileNotFoundError:
            if required:
                raise VPNObservationError() from None
            return False
        if not isinstance(config, dict) or config != {'backend': 'postgresql'} or not required:
            raise VPNObservationError()
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise VPNObservationError()
    except (OSError, ValueError, RecursionError):
        raise VPNObservationError() from None
    return True


def selected(path=None):
    if not enabled():
        return False
    if Path(path or SOURCE_PATH).resolve() != SOURCE_PATH.resolve():
        raise VPNObservationError('conflito')
    return True


def read():
    if not enabled():
        raise VPNObservationError('conflito')
    from flask import g, has_request_context
    key = '_sentinel_vpn_primary_group'
    cached = getattr(g, key, None) if has_request_context() else None
    if cached is None:
        cached = VPNObservationRepository().read_published()
        if has_request_context():
            setattr(g, key, cached)
    return deepcopy(cached)


def _invalidate():
    from flask import g, has_request_context
    if has_request_context():
        g.pop('_sentinel_vpn_primary_group', None)


@dataclass(repr=False)
class Publication:
    primary: bool
    revision: object = None
    previous: object = None
    consumed: bool = False


def begin():
    primary = enabled()
    snapshot = VPNObservationRepository().read() if primary else None
    return Publication(primary, snapshot.revision if snapshot else None,
                       deepcopy(snapshot.payload) if snapshot else None)


def publish_records(records, *, source, publication, collected_at=None):
    if not isinstance(publication, Publication) or publication.consumed:
        raise VPNObservationError('conflito')
    publication.consumed = True
    if not publication.primary or enabled() != publication.primary:
        raise VPNObservationError('conflito')
    now = collected_at or datetime.now().isoformat()
    old = {_key(row): row for row in publication.previous['records']}
    volatile = {'updated_at', 'changed_at', 'ultima_verificacao', 'ultima_atualizacao_mapa'}
    def signature(row):
        return {key: value for key, value in row.items() if key not in volatile}
    published = []
    try:
        for original in records:
            row = deepcopy(original)
            previous = old.get(_key(row))
            changed = previous is None or signature(previous) != signature(row)
            row['updated_at'] = now
            row['changed_at'] = now if changed else previous.get('changed_at') or now
            published.append(row)
    except (TypeError, KeyError):
        raise VPNObservationError('dados_invalidos') from None
    payload = {'source': source, 'updated_at': now, 'records': published}
    _invalidate()
    return VPNObservationRepository().save(payload, expected_revision=publication.revision).payload


def primary_records():
    return read().payload['records']


def project_records(records):
    """Revalidate an already scoped selection against the same request snapshot."""
    current = {_key(row): row for row in primary_records()}
    result = []
    for row in records:
        try:
            original = current[_key(row)]
        except (KeyError, TypeError):
            raise VPNObservationError('conflito') from None
        if row.get('regional') != original.get('regional'):
            raise VPNObservationError('conflito')
        result.append(deepcopy(original))
    return result


def replace_map(payload, available_regionals):
    """Replace VPN lists inside an already scoped response, never infer regional aliases."""
    current = primary_records()
    regional_map = {row['codigo']: row for row in payload.get('regionais') or [] if row.get('codigo')}
    for regional in regional_map.values():
        regional['vpns'] = []
    unmapped = []
    for original in current:
        row = deepcopy(original)
        code = row.get('regional')
        target = regional_map.get(code)
        row.setdefault('nome', row['tunel'])
        row.setdefault('ip', '')
        interface = row.get('interface')
        row.setdefault('descricao', interface if interface not in (None, '', 'N/A') else '')
        if target is not None:
            target['vpns'].append(row)
        elif code not in available_regionals:
            unmapped.append(row)
    # The caller applies the same access filter again after this replacement.
    payload.setdefault('unmapped', {})['vpns'] = unmapped
    return True
