"""Audit AP reader preparation; SQL is accessed only with --check-database."""

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import ap_reader as reader


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    report = {
        'modo': 'auditoria_preparacao_leitor_aps_unifi',
        'leitura_postgresql_habilitada': reader.enabled(),
        'integracao_telas_ativada': False, 'worker_instalado': False, 'superficies_preparadas': [],
        'fallback_local_preservado': True, 'postgresql_acessado': False,
        'coletor_executado': False, 'controladora_consultada': False, 'arquivos_modificados': False,
        'identidades_ips_e_credenciais_exportados': False,
    }
    if args.check_database:
        try:
            snapshot = reader.fetch_snapshot()
            report.update(
                postgresql_acessado=True, publicacao_sql_confere=True,
                aps_confirmados_e_validados=len(snapshot),
                sites_com_aps_validados=len({(item['controladora_id'], item['site_id']) for item in snapshot.values()}),
                aps_sem_vinculo_regional=sum(item['codigo_regional'] is None for item in snapshot.values()),
                por_status=dict(sorted(Counter(item['status'] for item in snapshot.values()).items())),
            )
        except Exception as exc:
            code = exc.code if isinstance(exc, reader.ApReadError) else 'falha_na_leitura'
            print(json.dumps({**report, 'publicacao_sql_confere': False, 'diagnostico': code,
                              'erro': 'Leitura SQL nao confirmada; fallback local preservado.'}))
            return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
