"""Inspect only the saved VPN group; no SQL, application, vault or equipment."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import stat
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.audit_ap_sources import _unique_object
from scripts.database.audit_vpn_sources import time_kind

SOURCE_PATH = ROOT / 'output/sentinel_operational_state.json'
MAX_BYTES = 32_000_000
MAX_RECORDS = 10_000
GROUP_FIELDS = frozenset({'source', 'updated_at', 'records'})
RECORD_FIELDS = frozenset({'device_namespace', 'device', 'firewall_serial', 'vdom', 'tunel',
    'nome', 'regional', 'interface', 'status', 'coletado_em', 'ultima_verificacao',
    'vpn_source', 'vdom_origem', 'comentario', 'updated_at', 'changed_at', 'vinculo_regional_origem',
    'ip', 'descricao', 'ultima_atualizacao_mapa'})


def load(raw):
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_BYTES:
        raise ValueError()
    def invalid(value):
        raise ValueError()
    state = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_object, parse_constant=invalid)
    if not isinstance(state, dict) or type(state.get('version')) is not int or state['version'] != 1:
        raise ValueError()
    groups = state.get('groups')
    group = groups.get('vpns') if isinstance(groups, dict) else None
    if not isinstance(group, dict) or not isinstance(group.get('records'), list) or len(group['records']) > MAX_RECORDS:
        raise ValueError()
    return group


def read(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError()
    with path.open('rb') as stream:
        return stream.read(MAX_BYTES + 1)


def summarize(group):
    records = group['records']
    sources, statuses, collected, legacy, origins = (Counter() for _ in range(5))
    identities, tunnels = Counter(), Counter()
    contexts = set()
    unknown = invalid = comments = unbound = missing_identity = 0
    for record in records:
        if not isinstance(record, dict):
            invalid += 1
            continue
        unknown += len(set(record) - RECORD_FIELDS)
        source = record.get('vpn_source')
        sources[source if isinstance(source, str) and source in {'fortimanager_proxy', 'fortigate_ssh'} else 'outra_ou_ausente'] += 1
        status = record.get('status')
        statuses[status if isinstance(status, str) and status in {'online', 'offline', 'up', 'down', 'unknown', 'warning'} else 'outro_ou_ausente'] += 1
        origin = record.get('vdom_origem')
        origins[origin if isinstance(origin, str) and origin in {'consulta_fortimanager', 'resposta_equipamento', 'vdom_desabilitado'} else 'outra_ou_ausente'] += 1
        collected[time_kind(record.get('coletado_em'))] += 1
        legacy[time_kind(record.get('ultima_verificacao'))] += 1
        key = tuple(record.get(field) for field in ('device_namespace', 'device', 'vdom', 'tunel'))
        if all(isinstance(value, str) and value.strip() for value in key):
            identities[key] += 1
            contexts.add(key[:3])
            tunnels[key[3]] += 1
        else:
            missing_identity += 1
        comments += isinstance(record.get('comentario'), str) and bool(record['comentario'])
        unbound += record.get('regional') in (None, '', 'SEM_REGIONAL')
    origin = group.get('source')
    return {'modo': 'simulacao_observacoes_vpns_sem_banco', 'vpns': len(records),
            'origem_grupo': origin if isinstance(origin, str) and origin in {'vpn_manual', 'mapa'} else 'outra_ou_ausente',
            'publicacao_grupo': time_kind(group.get('updated_at')), 'por_fonte': dict(sources),
            'por_status_declarado': dict(statuses), 'coletado_em_por_formato': dict(collected),
            'ultima_verificacao_por_formato': dict(legacy), 'por_origem_vdom': dict(origins),
            'contextos_namespace_dispositivo_vdom': len(contexts),
            'identidades_compostas_ausentes': missing_identity,
            'identidades_compostas_repetidas': sum(count > 1 for count in identities.values()),
            'nomes_tunel_repetidos': sum(count > 1 for count in tunnels.values()),
            'registros_invalidos': invalid, 'campos_desconhecidos_grupo': len(set(group) - GROUP_FIELDS),
            'campos_desconhecidos_registros': unknown, 'com_comentario': comments,
            'campos_apresentacao_mapa': {field: sum(isinstance(record, dict) and field in record for record in records)
                                       for field in ('ip', 'descricao', 'ultima_atualizacao_mapa')},
            'sem_rotulo_regional': unbound, 'vinculos_regionais_validados': False,
            'catalogo_regional_acessado': False, 'outros_grupos_incluidos_no_digest': False,
            'ordem_das_listas_preservada': True, 'comentarios_e_campos_preservados': True,
            'identidades_normalizadas_ou_fundidas': False, 'datas_convertidas_ou_inferidas': False,
            'hora_legada_usada_como_data_de_coleta': False, 'snapshot_atomico_entre_fontes': False,
            'saude_real_dos_tuneis_validada': False,
            'identidades_ips_comentarios_e_segredos_exportados': False,
            'postgresql_acessado': False, 'cofre_acessado': False, 'aplicativo_importado': False,
            'coletor_executado': False, 'equipamentos_consultados': False,
            'arquivos_modificados': False, 'backend_alterado': False}


def _text(value, *, required=False, limit=240):
    if value is None and not required:
        return
    if (not isinstance(value, str) or len(value) > limit or (required and not value)
            or '\x00' in value):
        raise ValueError()
    value.encode('utf-8')


def simulate(group, *, now, allow_empty=False):
    if not isinstance(group, dict) or not isinstance(group.get('records'), list):
        raise ValueError()
    report = summarize(group)
    if (len(group['records']) > MAX_RECORDS or (not group['records'] and not allow_empty)
            or report['registros_invalidos'] or report['campos_desconhecidos_grupo']
            or report['campos_desconhecidos_registros'] or report['identidades_compostas_ausentes']
            or report['identidades_compostas_repetidas'] or report['origem_grupo'] == 'outra_ou_ausente'
            or report['publicacao_grupo'] not in {'sem_fuso', 'com_fuso'}):
        raise ValueError()
    for record in group['records']:
        for field, value in record.items():
            _text(value, limit=16000 if field == 'comentario' else 4000)
        if record.get('vpn_source') != 'fortimanager_proxy' or record.get('vdom_origem') != 'consulta_fortimanager':
            raise ValueError()
        if not re.fullmatch(r'fortimanager:[A-Za-z0-9._:\[\]-]+:[A-Za-z0-9_.-]+', record['device_namespace']):
            raise ValueError()
        for field in ('device_namespace', 'device', 'vdom', 'tunel'):
            _text(record[field], required=True)
            if record[field] != record[field].strip() or any(ord(char) < 32 or ord(char) == 127 for char in record[field]):
                raise ValueError()
        if record.get('status') not in {'online', 'offline'} or time_kind(record.get('coletado_em')) != 'com_fuso':
            raise ValueError()
        stamp = datetime.fromisoformat(record['coletado_em'].replace('Z', '+00:00'))
        if stamp > now:
            raise ValueError()
        if time_kind(record.get('ultima_verificacao')) not in {'ausente', 'somente_hora_sem_data', 'sem_fuso', 'com_fuso'}:
            raise ValueError()
        for field in ('updated_at', 'changed_at', 'ultima_atualizacao_mapa'):
            if field in record and record[field] is not None and time_kind(record[field]) not in {'sem_fuso', 'com_fuso'}:
                raise ValueError()
    encoded = json.dumps(group, sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(',', ':')).encode()
    if len(encoded) > MAX_BYTES:
        raise ValueError()
    return {**report, 'digest_carga': hashlib.sha256(encoded).hexdigest(), 'validacao_completa_confirmada': True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=SOURCE_PATH)
    parser.add_argument('--allow-empty', action='store_true')
    args = parser.parse_args(argv)
    report, stage = {}, 'leitura_grupo_vpns'
    try:
        group = load(read(args.source))
        report = summarize(group)
        stage = 'validacao_grupo_vpns'
        report = simulate(group, now=datetime.now(timezone.utc), allow_empty=args.allow_empty)
        stage = 'estabilidade_grupo_vpns'
        if load(read(args.source)) != group:
            raise ValueError()
    except Exception:
        report.pop('digest_carga', None)
        report.update(modo='simulacao_vpns_nao_confirmada', etapa=stage,
                      validacao_completa_confirmada=False, arquivos_modificados=False,
                      backend_alterado=False, dados_sensiveis_exportados=False)
        print(json.dumps(report, ensure_ascii=True, indent=2))
        return 1
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
