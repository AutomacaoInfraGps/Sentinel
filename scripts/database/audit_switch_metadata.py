"""Read-only switch metadata primary audit; no inventory, JSON source or vault inspection."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.migrate_switch_metadata import allowed_runtime
from services import switch_metadata_storage as storage
from services.switch_metadata_repository import SwitchMetadataRepository, SwitchMetadataError


def inspect_metadata(*, check_database=False):
    report = {'modo': 'auditoria_persistencia_metadados_switches_somente_leitura',
              'backend': None, 'configuracao_confirmada': False,
              'fallback_json_permitido': None, 'estado_sql_confirmado': None,
              'postgresql_acesso_tentado': False, 'postgresql_acessado': False,
              'cadastro_json_lido': False, 'arquivos_modificados': False,
              'identidades_modelos_locais_e_segredos_exportados': False,
              'credenciais_switches_acessadas': False, 'equipamentos_consultados': False,
              'coletor_executado': False, 'vinculos_com_inventario_validados': False,
              'revisao_nao_identifica_campo_ou_autor_da_edicao': True,
              'consulta_nao_comprova_crud_pelo_navegador': True}
    try:
        if not allowed_runtime():
            raise SwitchMetadataError()
        active = storage.enabled()
        report.update(configuracao_confirmada=True, backend='postgresql_exclusivo' if active else 'legado',
                      fallback_json_permitido=not active)
        if check_database:
            if not active:
                raise SwitchMetadataError('conflito')
            report.update(postgresql_acesso_tentado=True, postgresql_acessado=None,
                          estado_sql_confirmado=False)
            snapshot = SwitchMetadataRepository().read()
            report.update(postgresql_acessado=True, estado_sql_confirmado=True,
                          revisao=snapshot.revision, registros_metadados=len(snapshot.payload),
                          cores_declarados=sum(record.get('is_core') is True
                                              for record in snapshot.payload.values()))
    except Exception as error:
        report['diagnostico'] = error.code if isinstance(error, SwitchMetadataError) else 'indisponivel'
        if check_database:
            report['estado_sql_confirmado'] = False
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    result = inspect_metadata(check_database=args.check_database)
    print(json.dumps(result, indent=2, ensure_ascii=True, allow_nan=False))
    confirmed = (result['estado_sql_confirmado'] is True if args.check_database else
                 result['configuracao_confirmada'] and result['backend'] == 'postgresql_exclusivo')
    return 0 if confirmed else 1


if __name__ == '__main__':
    raise SystemExit(main())
