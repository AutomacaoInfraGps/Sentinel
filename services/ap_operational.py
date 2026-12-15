"""Reconcile existing AP records with native collection evidence, without IO."""

from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta, timezone

from scripts.database.audit_ap_sources import _mac
from scripts.database.import_ap_catalog import CONTROLLER_ID
from scripts.database.import_server_catalog import _text
from scripts.database.import_vpn_catalog import _aware_time
from services.operational_ap_postgres import prepare_ap_snapshot


OBSERVATION_FIELDS = ('nome', 'ip', 'modelo_codigo', 'modelo', 'firmware', 'status',
                      'clientes', 'uptime', 'coletado_em', 'coleta_status_confirmada')
PROTECTED_STATUSES = {'maintenance', 'manutencao', 'inativo', 'inactive', 'disabled'}


def prepare_observations(source, regionals, *, now=None):
    """Use the native publication validator; never infer removal from absence."""
    now = now or datetime.now(timezone.utc)
    snapshot = prepare_ap_snapshot(source, {'regionais': regionals}, now)
    sites = {row[1]: row for row in snapshot.sites}
    native = {_mac(ap.get('mac')): ap for ap in source['aps'] if ap.get('coleta_status_confirmada') is True}
    observations = {}
    for row in snapshot.catalog.aps:
        site = sites[row[2]]
        if not site[3] or not timedelta(0) <= now - row[11] <= timedelta(hours=6):
            continue
        raw = native[_mac(row[1])]
        observations[(site[3], _mac(row[1]))] = {
            'record': {field: deepcopy(raw.get(field)) for field in OBSERVATION_FIELDS},
            'site_id': row[2], 'site': site[2], 'collected': row[11],
            'protected': raw.get('em_manutencao') is True or row[8] in PROTECTED_STATUSES,
        }
    return observations


def reconcile_records(records, observations, *, regional, now=None):
    now = now or datetime.now(timezone.utc)
    result = deepcopy(records)
    identities = Counter(_mac(item.get('mac')) for item in result)
    for item in result:
        try:
            mac = _mac(item.get('mac'))
            observation = observations.get((regional, mac))
            if (not mac or identities[mac] != 1 or not observation
                    or observation['protected'] or item.get('em_manutencao') is True
                    or item.get('em_manutencao') is not None and type(item['em_manutencao']) is not bool
                    or item.get('ativo') is not None and item.get('ativo') is not True
                    or item.get('status') in PROTECTED_STATUSES
                    or item.get('coleta_status_confirmada') is not True
                    or item.get('controladora_id', CONTROLLER_ID) != CONTROLLER_ID
                    or item.get('regional') != regional
                    or item.get('codigo_regional', regional) != regional
                    or item.get('site_id') != observation['site_id']
                    or _text(item.get('site'), required=True) != observation['site']):
                continue
            previous = _aware_time(item.get('coletado_em'))
            collected = observation['collected']
            if not previous < collected <= now or now - collected > timedelta(hours=6):
                continue
            fresh = observation['record']
            # A newer measurement alone must not recreate an unchanged alert.
            changed = (item.get('status'), _text(item.get('nome'), required=True)) != (
                fresh['status'], _text(fresh['nome'], required=True))
            if not changed and not item.get('changed_at'):
                item['changed_at'] = item.get('ultima_verificacao') or item.get('updated_at') or previous.isoformat()
            item.update(deepcopy(fresh))
            item['ultima_verificacao'] = collected.isoformat()
            item['updated_at'] = collected.isoformat()
            if changed:
                item['changed_at'] = collected.isoformat()
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
    return result
