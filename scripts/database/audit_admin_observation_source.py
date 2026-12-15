"""Audit the admin observation cache only; never SQL, approvals or collectors."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.audit_ap_sources import _time_kind, _unique_object

SOURCE_PATH = ROOT / 'output/dashboard_admins_cache.json'
MAX_BYTES = 16_000_000
LISTS = ('admins', 'novos', 'removidos', 'remocoes_pendentes')
FLAGS = ('consulta_valida', 'consulta_indisponivel', 'monitoramento_limitado',
         'offline', 'sem_permissao')
TOTALS = ('total_disp', 'total_alertas', 'total_offline', 'total_sem_perm',
          'total_indisponivel', 'total_ok')
ROOT_FIELDS = frozenset(('atualizado_em', 'dispositivos', 'admin_eventos', *TOTALS))
DEVICE_FIELDS = frozenset(('nome', 'tipo', 'serial', 'firewall_serial', 'motivo',
                           'ultima_coleta_valida', 'filter_state', 'filter_states', *LISTS, *FLAGS))


def _list_stats(value, *, present):
    if not present:
        return {'situacao': 'ausente'}
    if not isinstance(value, list):
        return {'situacao': 'nula' if value is None else 'invalida'}
    texts = [item for item in value if isinstance(item, str) and item.strip()]
    return {'situacao': 'lista', 'itens': len(value), 'itens_invalidos': len(value) - len(texts),
            'duplicados_exatos': len(texts) - len(set(texts)),
            'itens_com_espacos_externos': sum(item != item.strip() for item in texts)}


def audit(raw):
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_BYTES:
        raise ValueError()
    def reject_constant(value):
        raise ValueError()
    data = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_object,
                      parse_constant=reject_constant)
    if not isinstance(data, dict) or not isinstance(data.get('dispositivos'), dict):
        raise ValueError()
    devices = data['dispositivos']
    kinds, last_valid = Counter(), Counter()
    flags = {name: Counter() for name in FLAGS}
    lists = {name: Counter() for name in LISTS}
    invalid = empty_keys = spaced_keys = unknown = retained = contradictory = 0
    pending_devices = 0
    for key, device in devices.items():
        empty_keys += not key.strip()
        spaced_keys += key != key.strip()
        if not isinstance(device, dict):
            invalid += 1
            continue
        unknown += len(set(device) - DEVICE_FIELDS)
        kind = device.get('tipo')
        kinds[kind if isinstance(kind, str) and kind in (
            'fortigate', 'fortimanager', 'fortianalyzer') else 'ausente_ou_outro'] += 1
        last_valid[_time_kind(device.get('ultima_coleta_valida'))] += 1
        for name in FLAGS:
            value = device.get(name)
            category = ('ausente' if name not in device else 'nulo' if value is None else
                        'sim' if value is True else 'nao' if value is False else 'invalido')
            flags[name][category] += 1
        for name in LISTS:
            stats = _list_stats(device.get(name), present=name in device)
            lists[name][stats['situacao']] += 1
            for field in ('itens', 'itens_invalidos', 'duplicados_exatos', 'itens_com_espacos_externos'):
                lists[name][field] += stats.get(field, 0)
        confirmed = device.get('consulta_valida') is True
        contradictory += confirmed and any(device.get(name) is True for name in FLAGS[1:])
        admins = device.get('admins')
        retained += not confirmed and isinstance(admins, list) and bool(admins)
        pending = device.get('remocoes_pendentes')
        pending_devices += isinstance(pending, list) and bool(pending)
    events = data.get('admin_eventos')
    event_stats = {'situacao': 'ausente' if 'admin_eventos' not in data else
                   'lista' if isinstance(events, list) else 'invalida',
                   'itens': len(events) if isinstance(events, list) else None}
    return {
        'modo': 'auditoria_observacoes_admins_somente_leitura_sem_banco',
        'dispositivos': len(devices), 'dispositivos_invalidos': invalid,
        'chaves_vazias': empty_keys, 'chaves_com_espacos_externos': spaced_keys,
        'por_tipo': dict(kinds), 'publicacao': _time_kind(data.get('atualizado_em')),
        'ultima_coleta_valida': dict(last_valid), 'indicadores': flags, 'listas': lists,
        'dispositivos_com_contas_sem_consulta_valida_declarada': retained,
        'dispositivos_com_remocoes_pendentes': pending_devices,
        'indicadores_de_consulta_contraditorios': contradictory,
        'eventos_declarados': event_stats,
        'totais_declarados_validos': {name: data[name] for name in TOTALS
                                    if type(data.get(name)) is int and data[name] >= 0},
        'campos_raiz_desconhecidos': len(set(data) - ROOT_FIELDS),
        'campos_dispositivos_desconhecidos': unknown,
        'contagens_nao_sao_pessoas_unicas': True,
        'contas_observadas_nao_sao_aprovacoes': True,
        'ausencia_ou_falha_nao_comprova_remocao': True,
        'sequencia_de_duas_coletas_nao_validada_por_snapshot': True,
        'datas_convertidas_ou_inferidas': False,
        'historico_completo_de_acoes_nao_afirmado': True,
        'nomes_contas_motivos_eventos_e_segredos_exportados': False,
        'baseline_acessada': False, 'cofre_acessado': False, 'postgresql_acessado': False,
        'aplicativo_importado': False, 'coletor_executado': False,
        'equipamentos_consultados': False, 'arquivos_modificados': False, 'backend_alterado': False,
    }


def _read(path):
    with path.open('rb') as stream:
        return stream.read(MAX_BYTES + 1)


def simulate(raw, *, allow_empty=False):
    from services.admin_observation_repository import validate_report, AdminObservationError
    report = audit(raw)
    payload = validate_report(json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_object))
    if not payload['dispositivos'] and not allow_empty:
        raise AdminObservationError('dados_invalidos')
    canonical = json.dumps(payload, ensure_ascii=True, allow_nan=False,
                           sort_keys=True, separators=(',', ':')).encode()
    return {**report, 'modo': 'simulacao_observacoes_admins_sem_banco',
            'digest_carga': hashlib.sha256(canonical).hexdigest(),
            'ordem_das_listas_preservada': True, 'contas_normalizadas_ou_fundidas': False,
            'estado_completo_inclui_motivos_e_eventos_restritos': True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=SOURCE_PATH)
    parser.add_argument('--simulate', action='store_true')
    parser.add_argument('--allow-empty', action='store_true')
    args = parser.parse_args(argv)
    stage = 'leitura_origem'
    try:
        raw = _read(args.source)
        stage = 'estrutura_origem'
        if args.allow_empty and not args.simulate:
            raise ValueError()
        report = simulate(raw, allow_empty=args.allow_empty) if args.simulate else audit(raw)
        stage = 'estabilidade_origem'
        if _read(args.source) != raw:
            raise ValueError()
    except Exception:
        print(json.dumps({'modo': 'auditoria_nao_confirmada', 'etapa': stage,
                          'dados_sensiveis_exportados': False, 'arquivos_modificados': False,
                          'postgresql_acessado': False}))
        return 1
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
