"""Prepare a regional authorization snapshot without SQL, application imports or writes."""

import ast
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database import audit_regional_access_source as source
from services import regional_access_repository as repository


def read_sources(root=ROOT):
    root = Path(root).resolve()
    paths = {'base': root/'regional_access.py',
             **{target: root/'output'/source.FILES[kind] for target, kind in (
                 ('mappings', 'vinculos_exclusoes'), ('discovered', 'grupos_descobertos'),
                 ('audit', 'auditoria_administrativa'))}}
    before = {key: source.read_file(root, path) for key, path in paths.items()}
    tree = ast.parse(before['base'].decode('utf-8-sig'))
    node = next(item for item in tree.body if isinstance(item, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id == 'GROUP_REGIONALS'
                        for target in item.targets))
    base = ast.literal_eval(node.value)
    source.bindings(base)
    # Static values are sets: there is no list order to preserve in that source.
    # Refuse a future source shape change instead of sorting a meaningful list.
    if any(not isinstance(codes, set) for codes in base.values()):
        raise repository.RegionalAccessError('dados_invalidos')
    payload = {'base': {group: sorted(codes) for group, codes in base.items()}}
    for key in ('mappings', 'discovered', 'audit'):
        # Match the runtime reader's encoding; a BOM source needs a separate
        # decision, rather than becoming a grant that the old runtime ignored.
        payload[key] = json.loads(before[key].decode('utf-8'), object_pairs_hook=source.unique,
                                  parse_constant=source.reject)
    prepared = repository.validate(payload)
    if before != {key: source.read_file(root, path) for key, path in paths.items()}:
        raise repository.RegionalAccessError('conflito')
    return prepared


def summarize(payload):
    payload = repository.validate(payload)
    return {'modo': 'simulacao_permissoes_regionais_sem_banco',
            'validacao_completa_confirmada': True, 'postgresql_acessado': False,
            'base_estatica': source.bindings(payload['base'])[0],
            'vinculos_exclusoes': source.inspect_payload('vinculos_exclusoes', payload['mappings']),
            'grupos_descobertos': source.inspect_payload('grupos_descobertos', payload['discovered']),
            'auditoria_administrativa': source.inspect_payload('auditoria_administrativa', payload['audit']),
            'digest_carga': repository.public_digest(payload),
            'digest_nao_inclui_autores_nomes_exibidos_ou_ips': True,
            'digest_nao_substitui_comparacao_integral': True,
            'segunda_leitura_integral_confere': True, 'snapshot_atomico_entre_fontes': False,
            'ordem_das_listas_preservada': True, 'identidades_normalizadas_ou_fundidas': False,
            'datas_convertidas_ou_inferidas': False, 'descoberta_nao_convertida_em_aprovacao': True,
            'regras_de_acesso_reavaliadas': False, 'aplicativo_importado': False,
            'ad_consultado': False, 'cofre_acessado': False, 'arquivos_modificados': False,
            'permissoes_alteradas': False, 'backend_alterado': False,
            'grupos_codigos_autores_ips_e_segredos_exportados': False}


def main():
    try:
        report = summarize(read_sources())
    except Exception as error:
        print(json.dumps({'modo': 'simulacao_permissoes_regionais_nao_confirmada',
                          'codigo': error.code if isinstance(error, repository.RegionalAccessError) else 'dados_invalidos',
                          'arquivos_modificados': False, 'permissoes_alteradas': False,
                          'postgresql_acessado': False, 'backend_alterado': False}))
        return 1
    print(json.dumps(report, ensure_ascii=True, indent=2, allow_nan=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
