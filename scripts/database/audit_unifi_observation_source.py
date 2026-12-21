"""Inspect the complete saved UniFi snapshot; no application, SQL, vault or collection."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.audit_ap_sources import _mac, _time_kind, _unique_object
from scripts.database.audit_vpn_observation_source import read
from scripts.database.capture_ap_radio_catalog import _controller, _radios
from services.unifi_radio_collection import _identifier

SOURCE_PATH = ROOT / 'data/unifi.json'
MAX_BYTES = 32_000_000
ROOT_FIELDS = frozenset({'timestamp', 'total_aps', 'aps_online', 'aps_offline',
    'clientes_conectados', 'controller', 'sites', 'aps', 'interferencia_5ghz_por_site'})
AP_FIELDS = frozenset({'nome', 'ip', 'mac', 'modelo_codigo', 'modelo', 'firmware',
    'status', 'clientes', 'uptime', 'site', 'site_id', 'coletado_em',
    'coleta_status_confirmada', 'radios_nativos'})
SITE_FIELDS = frozenset({'id', 'nome', 'coletado_em', 'coleta_aps_confirmada', 'total_aps',
    'redes_wifi', 'coleta_wlans_confirmada', 'wlans_coletadas_em', 'wlans_configuradas', 'wlans_situacao'})
NETWORK_FIELDS = frozenset({'nome', 'rede', 'bandas', 'transmissao', 'ativo'})
WLAN_FIELDS = frozenset({'wlan_id', 'nome', 'networkconf_id', 'ativo', 'bandas', 'origem', 'coletado_em'})
CHANNEL_FIELDS = frozenset({'canal', 'qtd_aps', 'max_cu', 'avg_cu', 'avg_retry', 'risco', 'aps'})
INTERFERENCE_AP_FIELDS = frozenset({'nome', 'cu_total', 'cu_self_tx', 'cu_self_rx', 'tx_retry', 'clientes', 'risco'})


def load(raw):
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_BYTES:
        raise ValueError()
    def invalid(_value):
        raise ValueError()
    payload = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_object, parse_constant=invalid)
    if not isinstance(payload, dict):
        raise ValueError()
    return payload


def _tree(value, depth=0, budget=None):
    budget = [200000] if budget is None else budget
    budget[0] -= 1
    if depth > 24 or budget[0] < 0:
        raise ValueError()
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 1000 or '\x00' in key:
                raise ValueError()
            _tree(item, depth + 1, budget)
    elif isinstance(value, list):
        for item in value:
            _tree(item, depth + 1, budget)
    elif value is not None:
        if type(value) not in (str, bool, int, float):
            raise ValueError()
        if isinstance(value, str) and (len(value) > 16000 or '\x00' in value):
            raise ValueError()
        if type(value) is float and not math.isfinite(value):
            raise ValueError()


def summarize(payload):
    aps, sites = payload.get('aps'), payload.get('sites')
    if not isinstance(aps, list) or not isinstance(sites, list):
        raise ValueError()
    statuses, ap_dates, site_dates, rf_dates, wlan_states = (Counter() for _ in range(5))
    macs, site_ids = Counter(), Counter()
    invalid = unknown_ap = unknown_site = radios = configs = stats = wlans = wifi = missing_site = 0
    for ap in aps:
        if not isinstance(ap, dict):
            invalid += 1
            continue
        unknown_ap += len(set(ap) - AP_FIELDS)
        mac = _mac(ap.get('mac'))
        if mac:
            macs[mac] += 1
        else:
            invalid += 1
        status = ap.get('status')
        statuses[status if isinstance(status, str) and status in {'online', 'offline'} else 'outro_ou_ausente'] += 1
        ap_dates[_time_kind(ap.get('coletado_em'))] += 1
        missing_site += not bool(ap.get('site_id'))
        native = ap.get('radios_nativos')
        if isinstance(native, dict):
            radios += 1
            rf_dates[_time_kind(native.get('recebido_em'))] += 1
            for key in ('configuracoes', 'estatisticas'):
                rows = native.get(key)
                rows = rows.get('registros') if isinstance(rows, dict) else None
                if isinstance(rows, list):
                    if key == 'configuracoes':
                        configs += len(rows)
                    else:
                        stats += len(rows)
    for site in sites:
        if not isinstance(site, dict):
            invalid += 1
            continue
        unknown_site += len(set(site) - SITE_FIELDS)
        identity = site.get('id')
        if isinstance(identity, str) and identity:
            site_ids[identity] += 1
        else:
            invalid += 1
        site_dates[_time_kind(site.get('coletado_em'))] += 1
        state = site.get('wlans_situacao')
        wlan_states[state if isinstance(state, str) and state in {
            'confirmada', 'sem_confirmacao_api', 'identidade_ou_estrutura_invalida'} else 'outra_ou_ausente'] += 1
        wlans += len(site['wlans_configuradas']) if isinstance(site.get('wlans_configuradas'), list) else 0
        wifi += len(site['redes_wifi']) if isinstance(site.get('redes_wifi'), list) else 0
    return {'modo': 'simulacao_observacoes_unifi_sem_banco', 'aps': len(aps), 'sites': len(sites),
        'por_status_declarado': dict(statuses), 'publicacao': _time_kind(payload.get('timestamp')),
        'coletas_aps_por_formato': dict(ap_dates), 'coletas_sites_por_formato': dict(site_dates),
        'recebimentos_rf_por_formato': dict(rf_dates), 'aps_com_radios_nativos': radios,
        'configuracoes_radio': configs, 'estatisticas_radio': stats,
        'wlans_configuradas': wlans, 'redes_wifi_de_apresentacao': wifi,
        'situacoes_catalogos_wlan': dict(wlan_states), 'aps_sem_site_id_declarado': missing_site,
        'identidades_ap_repetidas': sum(value > 1 for value in macs.values()),
        'identidades_site_repetidas': sum(value > 1 for value in site_ids.values()),
        'registros_ou_identidades_invalidos': invalid,
        'campos_desconhecidos': {'raiz': len(set(payload) - ROOT_FIELDS), 'aps': unknown_ap, 'sites': unknown_site},
        'publicacao_nao_comprova_coleta_em_todos_sites': True,
        'ausencia_nao_comprova_exclusao_ou_offline': True,
        'ssid_nao_usado_como_identidade_wlan': True, 'interferencia_derivada_nao_recalculada': True,
        'datas_convertidas_ou_inferidas': False, 'ordem_e_campos_preservados': True,
        'identidades_normalizadas_ou_fundidas': False, 'vinculos_regionais_validados': False,
        'saude_real_ou_medicao_rf_validadas': False,
        'nomes_ssids_macs_ips_modelos_e_segredos_exportados': False,
        'postgresql_acessado': False, 'cadastro_regional_acessado': False, 'cofre_acessado': False,
        'aplicativo_importado': False, 'coletor_executado': False, 'controladora_consultada': False,
        'arquivos_modificados': False, 'backend_alterado': False}


def _known(value, fields):
    if not isinstance(value, dict) or set(value) - fields:
        raise ValueError()


def _time(value, now, *, optional=True):
    kind = _time_kind(value)
    if optional and kind == 'ausente':
        return
    if kind not in {'com_fuso', 'sem_fuso'}:
        raise ValueError()
    if kind == 'com_fuso' and datetime.fromisoformat(value.replace('Z', '+00:00')) > now:
        raise ValueError()


def simulate(payload, *, now, allow_empty=False):
    _tree(payload)
    report = summarize(payload)
    if (now.utcoffset() is None or len(payload['aps']) > 10000 or len(payload['sites']) > 2000
            or (not payload['aps'] and not allow_empty)
            or report['registros_ou_identidades_invalidos'] or report['identidades_ap_repetidas']
            or report['identidades_site_repetidas'] or any(report['campos_desconhecidos'].values())):
        raise ValueError()
    _time(payload.get('timestamp'), now, optional=False)
    controller = payload.get('controller')
    _known(controller, {'ip', 'porta', 'online'})
    _controller({'host': controller.get('ip'), 'porta': controller.get('porta')})
    if type(controller.get('online')) is not bool:
        raise ValueError()
    for field in ('total_aps', 'aps_online', 'aps_offline', 'clientes_conectados'):
        if type(payload.get(field)) is not int or payload[field] < 0:
            raise ValueError()
    ids = {site['id'] for site in payload['sites']}
    for ap in payload['aps']:
        for field in ('nome', 'ip', 'mac', 'modelo_codigo', 'modelo', 'firmware', 'site', 'site_id'):
            if field in ap and ap[field] is not None and not isinstance(ap[field], str):
                raise ValueError()
        if ap.get('status') not in {'online', 'offline'}:
            raise ValueError()
        for field in ('clientes', 'uptime'):
            if type(ap.get(field)) is not int or ap[field] < 0:
                raise ValueError()
        if ap.get('site_id') is not None and (not _identifier(ap['site_id']) or ap['site_id'] not in ids):
            raise ValueError()
        _time(ap.get('coletado_em'), now)
        if 'coleta_status_confirmada' in ap and type(ap['coleta_status_confirmada']) is not bool:
            raise ValueError()
        if ap.get('radios_nativos') is not None:
            native = ap['radios_nativos']
            _radios([native], now.isoformat())
            if _mac(native['mac']) != _mac(ap['mac']) or (ap.get('site_id') and native['site_id'] != ap['site_id']):
                raise ValueError()
    for site in payload['sites']:
        if not _identifier(site['id']) or not isinstance(site.get('nome'), str):
            raise ValueError()
        _time(site.get('coletado_em'), now)
        if type(site.get('total_aps')) is not int or site['total_aps'] < 0:
            raise ValueError()
        if 'coleta_aps_confirmada' in site and type(site['coleta_aps_confirmada']) is not bool:
            raise ValueError()
        networks = site.get('redes_wifi', [])
        if not isinstance(networks, list):
            raise ValueError()
        for network in networks:
            _known(network, NETWORK_FIELDS)
            if (not isinstance(network.get('nome'), str) or not isinstance(network.get('rede'), str)
                    or type(network.get('ativo')) is not bool):
                raise ValueError()
            for key in ('bandas', 'transmissao'):
                if not isinstance(network.get(key), list) or any(not isinstance(item, str) for item in network[key]):
                    raise ValueError()
        configured = site.get('wlans_configuradas', [])
        if not isinstance(configured, list):
            raise ValueError()
        if configured and site.get('coleta_wlans_confirmada') is not True:
            raise ValueError()
        identities = set()
        if 'coleta_wlans_confirmada' in site:
            if type(site['coleta_wlans_confirmada']) is not bool:
                raise ValueError()
            if site['coleta_wlans_confirmada']:
                if site.get('wlans_situacao') != 'confirmada' or _time_kind(site.get('wlans_coletadas_em')) != 'com_fuso':
                    raise ValueError()
                _time(site['wlans_coletadas_em'], now, optional=False)
            elif configured:
                raise ValueError()
        for wlan in configured:
            _known(wlan, WLAN_FIELDS)
            identity = wlan.get('wlan_id')
            if (not _identifier(identity) or identity in identities or not isinstance(wlan.get('nome'), str)
                    or not wlan['nome'].strip() or wlan.get('origem') != 'configuracao_unifi'
                    or (wlan.get('ativo') is not None and type(wlan['ativo']) is not bool)
                    or not isinstance(wlan.get('bandas'), list)
                    or any(not isinstance(item, str) for item in wlan['bandas'])
                    or (wlan.get('networkconf_id') is not None and not _identifier(wlan['networkconf_id']))
                    or _time_kind(wlan.get('coletado_em')) != 'com_fuso'):
                raise ValueError()
            if wlan['coletado_em'] != site.get('wlans_coletadas_em'):
                raise ValueError()
            identities.add(identity)
            _time(wlan['coletado_em'], now, optional=False)
    interference = payload.get('interferencia_5ghz_por_site', {})
    if not isinstance(interference, dict):
        raise ValueError()
    for channels in interference.values():
        if not isinstance(channels, list):
            raise ValueError()
        for channel in channels:
            _known(channel, CHANNEL_FIELDS)
            if not isinstance(channel.get('aps'), list):
                raise ValueError()
            for ap in channel['aps']:
                _known(ap, INTERFERENCE_AP_FIELDS)
    encoded = json.dumps(payload, ensure_ascii=True, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()
    if len(encoded) > MAX_BYTES:
        raise ValueError()
    return {**report, 'digest_carga': hashlib.sha256(encoded).hexdigest(), 'validacao_completa_confirmada': True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=SOURCE_PATH)
    parser.add_argument('--allow-empty', action='store_true')
    args = parser.parse_args(argv)
    report, stage = {}, 'leitura_snapshot_unifi'
    try:
        payload = load(read(args.source))
        report = summarize(payload)
        stage = 'validacao_snapshot_unifi'
        report = simulate(payload, now=datetime.now(timezone.utc), allow_empty=args.allow_empty)
        stage = 'estabilidade_snapshot_unifi'
        if load(read(args.source)) != payload:
            raise ValueError()
    except Exception:
        report.pop('digest_carga', None)
        report.update(modo='simulacao_unifi_nao_confirmada', etapa=stage,
            validacao_completa_confirmada=False, dados_sensiveis_exportados=False,
            arquivos_modificados=False, backend_alterado=False)
        print(json.dumps(report, ensure_ascii=True, indent=2))
        return 1
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
