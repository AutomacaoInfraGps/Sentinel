"""Audit primary server connectivity configuration; SQL access is explicit."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import server_observation_storage as storage
from scripts.database.migrate_server_observation import inspect_database
from services.server_observation_repository import ServerObservationRepository


def inspect_primary(*, check_database=False):
    report = {'modo': 'auditoria_persistencia_primaria_conectividade_servidores',
              'backend': 'postgresql_exclusivo', 'configuracao_confirmada': False,
              'fallback_local_permitido': False, 'estado_sql_confirmado': False,
              'postgresql_acesso_tentado': False, 'postgresql_acessado': False,
              'cadastro_json_lido': False, 'arquivos_modificados': False,
              'coletor_executado': False, 'equipamentos_consultados': False,
              'credenciais_servidores_acessadas': False, 'dados_sensiveis_exportados': False,
              'consulta_nao_comprova_coleta_ou_uso_na_tela': True}
    try:
        if not storage.enabled():
            return report
        report['configuracao_confirmada'] = True
        if check_database:
            report['postgresql_acesso_tentado'] = True
            report['postgresql_acessado'] = None
            checked = inspect_database(ServerObservationRepository())
            report.update(postgresql_acessado=True,
                          estado_sql_confirmado=checked['autoridade_inicializada'],
                          revisao=checked.get('revisao'), revisao_cadastro_sql=checked.get('revisao_cadastro_sql'),
                          alvos_ativos=checked.get('alvos_ativos'),
                          alvos_sem_observacao=checked.get('alvos_sem_observacao'),
                          arquivos_observacao=checked.get('arquivos_observacao'),
                          projecao_normalizada_conferida=checked.get('projecao_normalizada_conferida', False))
    except Exception:
        report.update(estado_sql_confirmado=False, diagnostico='conferencia_nao_confirmada')
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    report = inspect_primary(check_database=args.check_database)
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0 if report['configuracao_confirmada'] and (not args.check_database or report['estado_sql_confirmado']) else 1


if __name__ == '__main__':
    raise SystemExit(main())
