"""Complete firewall cache simulation; no SQL, vault, devices or application import."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.audit_ap_sources import _unique_object, _time_kind
from scripts.database.audit_firewall_cache import audit_payload, _expiry_kind
from services.firewall_observation_repository import (
    MAX_BYTES, ROOT_FIELDS, FIREWALL_FIELDS, LICENSE_FIELDS, FIRMWARE_FIELDS, validate_report,
)

SOURCE_PATH = ROOT / 'output/dashboard_firewalls_cache.json'


def load(raw):
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_BYTES:
        raise ValueError()
    def invalid_constant(value):
        raise ValueError()
    payload = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_object,
                         parse_constant=invalid_constant)
    if not isinstance(payload, dict) or not isinstance(payload.get('firewalls_por_regional'), dict):
        raise ValueError()
    return payload


def summarize(payload):
    legacy = audit_payload(payload)
    unknown = Counter(raiz=len(set(payload) - ROOT_FIELDS), firewalls=0, licencas=0,
                      firmware=0, datas_formatadas=0)
    dates, last_valid, expiries, statuses = Counter(), Counter(), Counter(), Counter()
    old = unavailable = firmware = maintenance = 0
    for records in payload['firewalls_por_regional'].values():
        for record in records if isinstance(records, list) else []:
            if not isinstance(record, dict):
                continue
            unknown['firewalls'] += len(set(record) - FIREWALL_FIELDS)
            dates[_time_kind(record.get('ultima_verificacao'))] += 1
            state = record.get('status_disponibilidade')
            statuses[state if isinstance(state, str) and state in {
                'online', 'offline', 'unknown', 'maintenance', 'inativo'} else 'ausente_ou_outro'] += 1
            maintenance += record.get('em_manutencao') is True
            update = record.get('firmware_update')
            if isinstance(update, dict):
                firmware += 1
                unknown['firmware'] += len(set(update) - FIRMWARE_FIELDS)
            formatted = record.get('ultima_verificacao_formatada')
            if isinstance(formatted, dict):
                unknown['datas_formatadas'] += len(set(formatted) - {'completa', 'data', 'hora'})
            licenses = record.get('licencas')
            for item in licenses if isinstance(licenses, list) else []:
                if not isinstance(item, dict):
                    continue
                unknown['licencas'] += len(set(item) - LICENSE_FIELDS)
                old += item.get('dados_anteriores') is True
                unavailable += item.get('status_indisponivel') is True
                last_valid[_time_kind(item.get('ultima_coleta_valida'))] += 1
                expiries[_expiry_kind(item.get('expiracao'))] += 1
    return {'modo': 'simulacao_observacoes_firewalls_sem_banco',
            'regionais': legacy['regionais_no_cache'], 'firewalls': legacy['firewalls'],
            'licencas': legacy['licencas'], 'seriais_duplicados_na_projecao_legada': legacy['seriais_duplicados'],
            'publicacao': _time_kind(payload.get('atualizado_em')),
            'coletas_declaradas': dict(dates), 'ultima_coleta_valida_licencas': dict(last_valid),
            'vencimentos_por_formato': dict(expiries), 'disponibilidade_declarada': dict(statuses),
            'licencas_com_dados_anteriores': old, 'licencas_com_indisponibilidade_declarada': unavailable,
            'firewalls_com_manutencao_declarada': maintenance, 'avaliacoes_firmware_presentes': firmware,
            'campos_desconhecidos': dict(unknown),
            'projecao_legada': {name: legacy[name] for name in ('estrutura_valida', 'erros', 'avisos')},
            'datas_convertidas_ou_inferidas': False, 'ordem_e_campos_preservados': True,
            'vinculos_regionais_ou_licencas_reavaliados': False,
            'disponibilidade_e_validade_nao_sao_equivalentes': True,
            'firmware_e_manutencao_nao_confirmados_novamente': True,
            'identidades_ips_motivos_urls_e_credenciais_exportados': False,
            'postgresql_acessado': False, 'cofre_acessado': False, 'aplicativo_importado': False,
            'coletor_executado': False, 'equipamentos_consultados': False,
            'arquivos_modificados': False, 'backend_alterado': False}


def simulate(raw, *, allow_empty=False):
    payload = validate_report(load(raw))
    report = summarize(payload)
    if payload.get('success') is not True or (not report['firewalls'] and not allow_empty):
        raise ValueError()
    canonical = json.dumps(payload, ensure_ascii=True, allow_nan=False,
                           sort_keys=True, separators=(',', ':')).encode()
    return {**report, 'digest_carga': hashlib.sha256(canonical).hexdigest(),
            'validacao_completa_confirmada': True}


def _read(path):
    with path.open('rb') as stream:
        return stream.read(MAX_BYTES + 1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=SOURCE_PATH)
    parser.add_argument('--allow-empty', action='store_true')
    args = parser.parse_args(argv)
    stage, report = 'leitura_origem', {}
    try:
        raw = _read(args.source)
        stage = 'estrutura_origem'
        report = summarize(load(raw))
        report = simulate(raw, allow_empty=args.allow_empty)
        stage = 'estabilidade_origem'
        if _read(args.source) != raw:
            raise ValueError()
    except Exception:
        report.pop('digest_carga', None)
        print(json.dumps({**report, 'modo': 'simulacao_nao_confirmada', 'etapa': stage,
                          'validacao_completa_confirmada': False,
                          'dados_sensiveis_exportados': False, 'arquivos_modificados': False,
                          'postgresql_acessado': False}, ensure_ascii=True, indent=2))
        return 1
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
