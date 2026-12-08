"""Audit firewall reader preparation; SQL requires --check-database and never enables it."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import firewall_reader as reader


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    report = {
        'modo': 'auditoria_preparacao_leitor_firewalls', 'leitura_postgresql_habilitada': reader.enabled(),
        'integracao_telas_ativada': False, 'worker_instalado': False, 'superficies_preparadas': [],
        'fallback_local_preservado': True, 'postgresql_acessado': False, 'coletor_executado': False,
        'equipamentos_consultados': False, 'arquivos_modificados': False,
        'identidades_ips_e_credenciais_exportados': False,
    }
    if args.check_database:
        try:
            snapshot = reader.fetch_snapshot()
            licenses = [license for item in snapshot.values() for license in item['licencas']]
            report.update(
                postgresql_acessado=True, publicacao_sql_confere=True, firewalls=len(snapshot), licencas=len(licenses),
                firewalls_com_firmware=sum(item['firmware'] is not None for item in snapshot.values()),
                licencas_sem_vencimento_conhecido=sum(item['expiracao_em'] is None and item['expiracao_data'] is None for item in licenses),
                licencas_com_dados_anteriores=sum(item['dados_anteriores'] for item in licenses),
                licencas_sem_coleta_conhecida=sum(item['coletado_em'] is None for item in licenses),
            )
        except Exception as exc:
            code = exc.code if isinstance(exc, reader.FirewallReadError) else 'falha_na_leitura'
            print(json.dumps({**report, 'publicacao_sql_confere': False, 'diagnostico': code,
                              'erro': 'Leitura SQL nao confirmada; fallback local preservado.'}))
            return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
