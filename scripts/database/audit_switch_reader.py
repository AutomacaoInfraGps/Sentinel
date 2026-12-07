"""Audit disabled switch reader preparation; SQL is explicit and no setting is changed."""

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import switch_reader as reader


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    result = {
        'modo': 'auditoria_preparacao_leitor_switches',
        'leitura_postgresql_habilitada': reader.enabled(),
        'integracao_telas_ativada': False, 'worker_instalado': False,
        'fallback_local_preservado': True, 'postgresql_acessado': False,
        'coletor_executado': False, 'zabbix_consultado': False,
        'jobs_executados': False, 'arquivos_modificados': False,
        'identidades_ips_e_credenciais_exportados': False,
    }
    if args.check_database:
        if not reader.allowed_runtime():
            print(json.dumps({**result, 'erro': 'Execute somente no Rigel fora do perfil HML.'}))
            return 1
        try:
            snapshot = reader.fetch_snapshot()
            result.update(
                postgresql_acessado=True, switches=len(snapshot),
                por_status=dict(Counter(item['status'] for item in snapshot.values())),
                sem_vinculo_regional=sum(item['codigo_regional'] is None for item in snapshot.values()),
                publicacao_sql_confere=True,
            )
        except Exception:
            print(json.dumps({**result, 'publicacao_sql_confere': False,
                              'erro': 'Publicacao ou consulta SQL indisponivel; fallback local preservado.'}))
            return 1
    print(json.dumps(result, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
