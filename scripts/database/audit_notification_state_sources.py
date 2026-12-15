"""Audit per-user notification state without importing the app or exporting identities."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
LIST_FIELDS = ('seen_ids', 'dismissed_ids')
TIME_FIELDS = ('viewed_at', 'cleared_at')


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Chaves JSON repetidas.')
        result[key] = value
    return result


def _time_kind(value):
    if value is None or value == '':
        return 'ausente'
    if not isinstance(value, str):
        return 'invalido'
    try:
        if 'T' not in value:
            return 'invalido'
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return 'com_fuso' if stamp.utcoffset() is not None else 'sem_fuso'
    except (ValueError, OverflowError):
        return 'invalido'


def audit_payload(payload, now):
    if not isinstance(payload, dict) or now.utcoffset() is None:
        raise ValueError('Estrutura ou horario invalido.')
    users = payload.get('users')
    if not isinstance(users, dict):
        raise ValueError('Mapa de usuarios ausente ou invalido.')
    result = {'usuarios': len(users), 'estados_de_usuario_invalidos': 0,
              'identidades_vazias': 0, 'identidades_com_espacos_externos': 0,
              'grupos_candidatos_colisao_apos_normalizacao': 0,
              'campos_raiz_desconhecidos': len(set(payload) - {'users'}),
              'campos_de_usuario_desconhecidos': 0, 'ids_vistos_e_dispensados_mesmo_usuario': 0,
              'usuarios_sem_marcas': 0, 'ids_em_varios_usuarios_sem_fusao': 0,
              'horarios_por_campo': {field: Counter() for field in TIME_FIELDS},
              'horarios_com_fuso_futuros': 0,
              'listas': {field: {'ausentes': 0, 'nulas': 0, 'invalidas': 0, 'itens': 0,
                                 'itens_invalidos': 0, 'duplicados_exatos': 0,
                                 'ids_com_espacos_externos': 0, 'usuarios_acima_limite_atual_2000': 0,
                                 'formatos': Counter()} for field in LIST_FIELDS}}
    normalized, owners = Counter(), defaultdict(set)
    for username, state in users.items():
        result['identidades_vazias'] += not username.strip()
        result['identidades_com_espacos_externos'] += username != username.strip()
        normalized[username.strip().casefold()] += 1
        if not isinstance(state, dict):
            result['estados_de_usuario_invalidos'] += 1
            continue
        result['campos_de_usuario_desconhecidos'] += len(set(state) - set(LIST_FIELDS + TIME_FIELDS))
        sets = {}
        for field in LIST_FIELDS:
            stats = result['listas'][field]
            if field not in state:
                stats['ausentes'] += 1
            entries = state.get(field, [])
            if entries is None:
                stats['nulas'] += 1
                entries = []
            if not isinstance(entries, list):
                stats['invalidas'] += 1
                entries = []
            stats['itens'] += len(entries)
            stats['usuarios_acima_limite_atual_2000'] += len(entries) > 2000
            valid = [value for value in entries if isinstance(value, str) and value.strip()]
            stats['itens_invalidos'] += len(entries) - len(valid)
            stats['duplicados_exatos'] += len(valid) - len(set(valid))
            sets[field] = set(valid)
            for value in valid:
                stats['ids_com_espacos_externos'] += value != value.strip()
                stats['formatos']['hex_24' if re.fullmatch('[0-9a-f]{24}', value) else 'outro_textual'] += 1
                owners[value].add(username)
        result['usuarios_sem_marcas'] += not any(sets.values())
        result['ids_vistos_e_dispensados_mesmo_usuario'] += len(sets['seen_ids'] & sets['dismissed_ids'])
        for field in TIME_FIELDS:
            kind = _time_kind(state.get(field))
            result['horarios_por_campo'][field][kind] += 1
            if kind == 'com_fuso':
                result['horarios_com_fuso_futuros'] += datetime.fromisoformat(state[field].replace('Z', '+00:00')) > now
    result['grupos_candidatos_colisao_apos_normalizacao'] = sum(count > 1 for count in normalized.values())
    result['ids_em_varios_usuarios_sem_fusao'] = sum(len(values) > 1 for values in owners.values())
    result['estrutura_compativel_com_listas_textuais'] = not (
        result['estados_de_usuario_invalidos'] or result['identidades_vazias']
        or any(value['invalidas'] or value['itens_invalidos'] for value in result['listas'].values()))
    return result


def audit_source(root=ROOT, now=None):
    now = now or datetime.now(timezone.utc)
    path = Path(root) / 'output/notification_user_state.json'
    report = {'modo': 'auditoria_estado_notificacoes_somente_leitura_sem_banco',
              'auditado_em_utc': now.isoformat(), 'postgresql_acessado': False,
              'aplicativo_importado': False, 'coletor_executado': False,
              'equipamentos_consultados': False, 'arquivos_modificados': False,
              'usuarios_ids_mensagens_e_credenciais_exportados': False,
              'identidades_normalizadas_ou_fundidas': False,
              'datas_sem_fuso_nao_convertidas': True, 'mtime_nao_usado_como_data_de_acao': True,
              'marcas_nao_comprovam_resolucao_do_alerta': True,
              'historico_de_eventos_ou_trilha_de_acoes_nao_afirmados': True,
              'ausencia_de_id_nao_comprova_exclusao_do_evento': True,
              'listas_limitadas_a_2000_na_escrita_atual': True}
    try:
        raw = path.read_bytes()
        payload = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_keys)
        summary = audit_payload(payload, now)
        source = {'situacao': 'lido', **summary} if path.read_bytes() == raw else {'situacao': 'alterado_durante_leitura'}
    except FileNotFoundError:
        source = {'situacao': 'ausente'}
    except Exception:
        source = {'situacao': 'leitura_ou_estrutura_invalida'}
    return {**report, 'fonte': source}


def main(argv=None):
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        print(json.dumps({'erro': 'Execute somente no Rigel fora do perfil HML.'}))
        return 1
    report = audit_source()
    print(json.dumps(report, indent=2, ensure_ascii=True, allow_nan=False))
    return 0 if report['fonte']['situacao'] in ('lido', 'ausente') else 1


if __name__ == '__main__':
    raise SystemExit(main())
