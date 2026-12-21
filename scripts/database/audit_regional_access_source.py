"""Inspect regional authorization sources without importing the app or querying AD/SQL."""

import ast
from collections import Counter
import json
from pathlib import Path
import stat

ROOT = Path(__file__).resolve().parents[2]
MAX_BYTES = 16 * 1024**2
FILES = {'vinculos_exclusoes': 'regional_access_mappings.json',
         'grupos_descobertos': 'regional_access_discovered.json',
         'auditoria_administrativa': 'regional_access_audit.json'}


def reject(value):
    raise ValueError()


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError()
        result[key] = value
    return result


def read_file(root, path):
    # Reject junctions/symlinks even when their destination is still inside root.
    if path == root or not path.is_relative_to(root):
        raise ValueError()
    current = path
    while current != root:
        info = current.lstat()
        if (stat.S_ISLNK(info.st_mode) or
                getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)):
            raise ValueError()
        current = current.parent
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError()
    with path.open('rb') as stream:
        raw = stream.read(MAX_BYTES+1)
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError()
    return raw


def moment(value):
    from datetime import datetime
    if value is None or value == '':
        return 'ausente'
    if not isinstance(value, str) or not any(separator in value for separator in ('T', ' ')):
        return 'invalida'
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return 'com_fuso' if parsed.utcoffset() is not None else 'sem_fuso'
    except ValueError:
        return 'invalida'


def bindings(value):
    if not isinstance(value, dict):
        raise ValueError()
    groups = links = duplicates = spaces = 0
    pairs = set()
    for group, codes in value.items():
        if not isinstance(group, str) or not group.strip() or not isinstance(codes, (list, set)):
            raise ValueError()
        if any(not isinstance(code, str) or not code.strip() for code in codes):
            raise ValueError()
        groups += 1
        links += len(codes)
        duplicates += len(codes)-len(set(codes))
        spaces += (group != group.strip()) + sum(code != code.strip() for code in codes)
        pairs.update((group, code) for code in codes)
    return {'grupos': groups, 'vinculos': links, 'duplicados_exatos': duplicates,
            'textos_com_espacos_externos': spaces}, pairs


def inspect_payload(kind, payload):
    if not isinstance(payload, dict):
        raise ValueError()
    result = {'publicacao': moment(payload.get('updated_at'))}
    if kind == 'vinculos_exclusoes':
        added, added_pairs = bindings(payload.get('mappings', {}))
        excluded, excluded_pairs = bindings(payload.get('excluded', {}))
        result.update(adicionais=added, exclusoes=excluded,
                      vinculos_nas_duas_listas=len(added_pairs & excluded_pairs),
                      campos_raiz_desconhecidos=len(set(payload)-{'mappings', 'excluded', 'updated_at'}))
    elif kind == 'grupos_descobertos':
        groups = payload.get('groups', {})
        if not isinstance(groups, dict):
            raise ValueError()
        states, times = Counter(), Counter()
        unknown = 0
        for group, record in groups.items():
            if not group.strip() or not isinstance(record, dict):
                raise ValueError()
            state = record.get('status')
            states[state if state in ('pending', 'approved') else 'outro_ou_ausente'] += 1
            for key in ('first_seen', 'last_seen', 'approved_at'):
                times[moment(record.get(key))] += 1
            unknown += len(set(record)-{'first_seen', 'last_seen', 'status', 'approved_regional', 'approved_at'})
        result.update(grupos=len(groups), estados=dict(states), formatos_datas=dict(times),
                      campos_grupos_desconhecidos=unknown,
                      campos_raiz_desconhecidos=len(set(payload)-{'groups', 'updated_at'}))
    else:
        events = payload.get('events', [])
        if not isinstance(events, list):
            raise ValueError()
        actions, times = Counter(), Counter()
        unknown = no_actor = 0
        for event in events:
            if not isinstance(event, dict):
                raise ValueError()
            action = event.get('action')
            actions[action if action in ('add', 'update', 'delete', 'restore') else 'outra_ou_ausente'] += 1
            times[moment(event.get('timestamp'))] += 1
            actor = event.get('actor')
            no_actor += not isinstance(actor, str) or not actor.strip()
            unknown += len(set(event)-{'timestamp', 'actor', 'actor_display', 'source_ip', 'action',
                                       'group', 'old_regional', 'new_regional'})
        result.update(eventos=len(events), acoes=dict(actions), formatos_datas=dict(times),
                      eventos_sem_autor_preenchido=no_actor, campos_eventos_desconhecidos=unknown,
                      campos_raiz_desconhecidos=len(set(payload)-{'events', 'updated_at'}),
                      historico_completo_nao_afirmado=True)
    return result


def audit(root=ROOT):
    root = Path(root).resolve()
    result = {'modo': 'levantamento_permissoes_regionais_somente_leitura_sem_banco',
              'auditoria_confirmada': False, 'fontes': {}, 'aplicativo_importado': False,
              'postgresql_acessado': False, 'ad_consultado': False, 'cofre_acessado': False,
              'arquivos_modificados': False, 'permissoes_alteradas': False, 'backend_alterado': False,
              'grupos_codigos_autores_ips_e_segredos_exportados': False,
              'snapshot_atomico_entre_fontes': False, 'regras_de_acesso_reavaliadas': False,
              'fonte_efetiva_no_processo_web_comprovada': False,
              'identidades_normalizadas_ou_fundidas': False,
              'ausencia_de_arquivo_nao_comprova_migracao': True,
              'campos_desconhecidos_exigem_revisao_antes_da_carga': True}
    try:
        code = read_file(root, root/'regional_access.py').decode('utf-8-sig')
        tree = ast.parse(code)
        assignment = next(node for node in tree.body if isinstance(node, ast.Assign)
                          and any(isinstance(target, ast.Name) and target.id == 'GROUP_REGIONALS'
                                  for target in node.targets))
        base, _ = bindings(ast.literal_eval(assignment.value))
        result['base_estatica_no_codigo'] = base
    except (OSError, ValueError, TypeError, SyntaxError, StopIteration, UnicodeError, RecursionError):
        result['base_estatica_no_codigo'] = {'leitura_confirmada': False}
        return result
    confirmed = True
    for kind, name in FILES.items():
        path = root/'output'/name
        try:
            raw = read_file(root, path)
            payload = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique, parse_constant=reject)
            report = inspect_payload(kind, payload)
            result['fontes'][kind] = {'presente': True, 'leitura_confirmada': True,
                                     'bom_utf8_presente': raw.startswith(b'\xef\xbb\xbf'), **report}
        except FileNotFoundError:
            result['fontes'][kind] = {'presente': False, 'leitura_confirmada': True}
        except (OSError, ValueError, TypeError, UnicodeError, RecursionError):
            result['fontes'][kind] = {'leitura_confirmada': False, 'diagnostico': 'fonte_nao_confirmada'}
            confirmed = False
    result['auditoria_confirmada'] = confirmed
    return result


def main():
    report = audit()
    print(json.dumps(report, ensure_ascii=True, indent=2, allow_nan=False))
    return 0 if report['auditoria_confirmada'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
