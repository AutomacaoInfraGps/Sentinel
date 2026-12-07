"""Readiness audit only. SQL requires --check-database; never enables the reader."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import fortimanager_vpn_reader as reader


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    result = {
        'modo': 'auditoria_preparacao_leitor_vpns_fortimanager',
        'leitura_postgresql_habilitada': reader.enabled(),
        'integracao_telas_ativada': False, 'fallback_local_preservado': True,
        'postgresql_acessado': False, 'coletor_executado': False,
        'arquivos_modificados': False, 'identidades_ips_e_credenciais_exportados': False,
    }
    if args.check_database:
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            print(json.dumps({**result, 'erro': 'Execute a consulta SQL somente no Rigel fora do perfil HML.'}))
            return 1
        result['postgresql_acessado'] = True
        try:
            snapshot = reader.fetch_snapshot()
            times = [datetime.fromisoformat(item['coletado_em']) for item in snapshot.values()]
            result.update(
                vpns=len(snapshot), por_status=dict(Counter(item['status'] for item in snapshot.values())),
                coletado_em_utc=min(times).isoformat(),
                idade_coleta_segundos=round((datetime.now(timezone.utc) - min(times)).total_seconds(), 3),
                publicacao_sql_confere=True,
            )
        except Exception:
            print(json.dumps({**result, 'publicacao_sql_confere': False,
                              'erro': 'Consulta ou validacao SQL indisponivel; nenhuma configuracao alterada.'}))
            return 1
    print(json.dumps(result, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
