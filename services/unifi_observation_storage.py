"""Explicit primary UniFi boundary; no local fallback or equipment collection."""

from copy import deepcopy
from dataclasses import dataclass
import json
import os
from pathlib import Path

from scripts.database.audit_ap_sources import _mac
from scripts.database.capture_ap_radio_catalog import _controller
from services.unifi_observation_repository import UniFiObservationError, UniFiObservationRepository

ROOT = Path(__file__).resolve().parents[1]
SOURCE_PATH = ROOT / 'data/unifi.json'
CONFIG_PATH = ROOT / 'instance/unifi-observation-storage.json'
REQUIRED_PATH = ROOT / 'instance/unifi-observation-sql-only.json'


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise UniFiObservationError('dados_invalidos')
        result[key] = value
    return result


def enabled():
    try:
        required = REQUIRED_PATH.exists()
        if required:
            guard = json.loads(REQUIRED_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
            if not isinstance(guard, dict) or set(guard) != {'version'} or type(guard['version']) is not int or guard['version'] != 1:
                raise UniFiObservationError()
        try:
            config = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
        except FileNotFoundError:
            if required:
                raise UniFiObservationError() from None
            return False
        if config != {'backend': 'postgresql'} or not required:
            raise UniFiObservationError()
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise UniFiObservationError()
    except (OSError, ValueError, RecursionError):
        raise UniFiObservationError() from None
    return True


def selected(path):
    if not enabled():
        return False
    if Path(path).resolve() != SOURCE_PATH.resolve():
        raise UniFiObservationError('conflito')
    return True


def display_enabled():
    from flask import g, has_app_context
    key = '_sentinel_unifi_primary_selected'
    if has_app_context() and hasattr(g, key):
        return getattr(g, key)
    value = enabled()
    if has_app_context():
        setattr(g, key, value)
    return value


def _current():
    from flask import g, has_app_context
    key = '_sentinel_unifi_primary_projection'
    cached = getattr(g, key, None) if has_app_context() else None
    if cached is None:
        if not enabled():
            raise UniFiObservationError('conflito')
        cached = UniFiObservationRepository().read_projection()
        if has_app_context():
            setattr(g, key, cached)
    return cached


def read_projection():
    return deepcopy(_current())


def read():
    return deepcopy(_current()[0])


@dataclass(repr=False)
class Publication:
    primary: bool
    revision: object = None
    consumed: bool = False


def begin():
    primary = enabled()
    snapshot = UniFiObservationRepository().read() if primary else None
    return Publication(primary, snapshot.revision if snapshot else None)


def publish(path, payload, publication):
    if not isinstance(publication, Publication) or publication.consumed:
        raise UniFiObservationError('conflito')
    publication.consumed = True
    if not publication.primary or not selected(path):
        raise UniFiObservationError('conflito')
    from flask import g, has_app_context
    if has_app_context():
        g.pop('_sentinel_unifi_primary_projection', None)
        g.pop('_sentinel_unifi_primary_selected', None)
    return UniFiObservationRepository().save(payload, expected_revision=publication.revision)


def resolve_site(regionals, label):
    snapshot, bindings = _current()
    matches = [site for site in snapshot.payload['sites'] if site['nome'] == label]
    if len(matches) != 1:
        return None
    code = bindings[matches[0]['id']]
    return code if code in regionals else None


def project_aps(records, *, controller, regional, maintenance_overlay=False):
    snapshot, bindings = _current()
    try:
        actual = _controller({'host': controller['ip'], 'porta': controller['porta']})
        expected = _controller({'host': snapshot.payload['controller']['ip'], 'porta': snapshot.payload['controller']['porta']})
        if actual != expected:
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        raise UniFiObservationError('conflito') from None
    index = {_mac(ap['mac']): ap for ap in snapshot.payload['aps']}
    result = []
    seen = set()
    for original in records:
        identity = _mac(original.get('mac'))
        match = index.get(identity)
        if (match is None or original.get('site_id') != match['site_id']
                or bindings[match['site_id']] != regional
                or original.get('regional', regional) != regional or identity in seen):
            raise UniFiObservationError('conflito')
        seen.add(identity)
        projected = deepcopy(match)
        if (maintenance_overlay and original.get('ip') == match.get('ip')
                and (original.get('em_manutencao') is True or original.get('ativo') is False)):
            for field in ('status', 'ativo', 'em_manutencao', 'maintenance_scope', 'maintenance_source'):
                if field in original:
                    projected[field] = deepcopy(original[field])
        result.append(projected)
    return result


def validate_catalog(payload, regionals):
    snapshot, bindings = _current()
    source_sites = {site['id']: site for site in snapshot.payload['sites']}
    for site in payload.get('sites') or []:
        code = bindings.get(site.get('id'))
        if code in regionals:
            expected = source_sites[site['id']]
            if (site.get('nome') != expected['nome'] or site.get('regional', code) != code
                    or any(site.get(key) != expected.get(key) for key in (
                        'wlans_configuradas', 'coleta_wlans_confirmada', 'wlans_coletadas_em'))):
                raise UniFiObservationError('conflito')
    source_aps = {_mac(ap['mac']): ap for ap in snapshot.payload['aps']}
    for ap in payload.get('aps') or []:
        code = bindings.get(ap.get('site_id'))
        if code in regionals:
            expected = source_aps.get(_mac(ap.get('mac')))
            if (expected is None or expected['site_id'] != ap.get('site_id')
                    or ap.get('radios_nativos') != expected.get('radios_nativos')
                    or ap.get('coletado_em') != expected.get('coletado_em')):
                raise UniFiObservationError('conflito')


def replace_map(payload):
    snapshot, bindings = _current()
    parents = {row['codigo']: row for row in payload.get('regionais') or [] if row.get('codigo')}
    overlays = {}
    for code, parent in parents.items():
        for ap in parent.get('aps') or []:
            overlays[(code, _mac(ap.get('mac')), ap.get('site_id'), ap.get('ip'))] = ap
    for parent in parents.values():
        parent['aps'] = []
    unmapped = []
    for original in snapshot.payload['aps']:
        ap = deepcopy(original)
        code = bindings[ap['site_id']]
        ap['regional'] = code or 'SEM_REGIONAL'
        ap['descricao'] = ap.get('modelo') or ap.get('modelo_codigo') or ''
        ap['ultima_verificacao'] = ap.get('coletado_em')
        overlay = overlays.get((code, _mac(ap['mac']), ap['site_id'], ap.get('ip')), {})
        if overlay.get('em_manutencao') is True or overlay.get('ativo') is False:
            for field in ('status', 'ativo', 'em_manutencao', 'maintenance_scope', 'maintenance_source'):
                if field in overlay:
                    ap[field] = deepcopy(overlay[field])
        if code in parents:
            parents[code]['aps'].append(ap)
        elif code is None:
            unmapped.append(ap)
    payload.setdefault('unmapped', {})['aps'] = unmapped
    # A response with only unbound APs still needs the final permission filter.
    return set(parents) | {None}


def operational_records():
    snapshot, bindings = _current()
    result = []
    for original in snapshot.payload['aps']:
        ap = deepcopy(original)
        ap['regional'] = bindings[ap['site_id']] or 'SEM_REGIONAL'
        ap['ultima_verificacao'] = ap.get('coletado_em')
        result.append(ap)
    return result


def filter_payload(payload, regionals, allowed):
    snapshot, bindings = _current()
    result = deepcopy(payload)
    permitted = {identity for identity, code in bindings.items() if code in regionals and allowed(code)}
    result['aps'] = [ap for ap in result.get('aps') or [] if ap.get('site_id') in permitted]
    result['sites'] = [site for site in result.get('sites') or [] if site.get('id') in permitted]
    labels = {site['nome'] for site in snapshot.payload['sites'] if site['id'] in permitted}
    result['interferencia_5ghz_por_site'] = {name: rows for name, rows in
        result.get('interferencia_5ghz_por_site', {}).items() if name in labels}
    result.update(total_aps=len(result['aps']),
        aps_online=sum(ap.get('status') == 'online' for ap in result['aps']),
        aps_offline=sum(ap.get('status') == 'offline' for ap in result['aps']),
        aps_maintenance=sum(ap.get('em_manutencao') is True for ap in result['aps']),
        clientes_conectados=sum(ap.get('clientes', 0) for ap in result['aps']))
    return result
