"""Simulate a configuration snapshot without SQL, application imports or writes."""

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database import audit_access_review_configuration_source as source
from services import access_review_configuration_repository as repository


def capture(root):
    result = {}
    for name in repository.SOURCES:
        path = Path(root)/'config'/f'{name}.json'
        try:
            result[name] = source.read_bytes(path)
        except FileNotFoundError:
            result[name] = None
    return result


def read_sources(root=source.DATA_ROOT):
    before = capture(root)
    payload = {name: None if raw is None else json.loads(raw.decode('utf-8-sig'),
               object_pairs_hook=source.unique, parse_constant=source.reject_constant)
               for name,raw in before.items()}
    if any(raw is not None and payload[name] is None for name,raw in before.items()):
        raise repository.ConfigurationStoreError('dados_invalidos')
    prepared = repository.validate(payload)
    if before != capture(root):
        raise repository.ConfigurationStoreError('conflito')
    return prepared


def summarize(payload):
    payload = repository.validate(payload)
    return {'modo':'simulacao_configuracoes_revisao_acessos_sem_banco',
            'validacao_estrutural_confirmada':True, 'validacao_funcional_completa':False,
            'fontes_presentes':sum(value is not None for value in payload.values()),
            'fontes_ausentes':[name for name,value in payload.items() if value is None],
            'fontes':{name: {'presente':False} if value is None else
                     {'presente':True, **source.summarize(name,value)} for name,value in payload.items()},
            'digest_carga':repository.public_digest(payload),
            'digest_limitado_a_presenca_campos_e_parametros_nao_textuais':True,
            'digest_nao_substitui_comparacao_integral':True,
            'ausencia_objeto_vazio_e_campos_ausentes_distintos':True,
            'defaults_nao_materializados':True, 'ordem_e_valores_preservados':True,
            'http_tls_e_destinos_nao_alterados':True,
            'snapshot_atomico_entre_fontes':False, 'ambiente_efetivo_web_pad_nao_comprovado':True,
            'aplicativo_importado':False, 'postgresql_acessado':False, 'cofre_acessado':False,
            'jobs_executados':False, 'automate_acionado':False, 'arquivos_modificados':False,
            'backend_alterado':False, 'nomes_enderecos_contas_caminhos_e_segredos_exportados':False}


def main():
    try:
        report = summarize(read_sources())
        report['segunda_leitura_integral_confere'] = True
    except Exception as error:
        print(json.dumps({'modo':'simulacao_configuracoes_revisao_acessos_nao_confirmada',
                          'codigo':error.code if isinstance(error,repository.ConfigurationStoreError) else 'dados_invalidos',
                          'postgresql_acessado':False, 'arquivos_modificados':False, 'backend_alterado':False}))
        return 1
    print(json.dumps(report, ensure_ascii=True, indent=2, allow_nan=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
