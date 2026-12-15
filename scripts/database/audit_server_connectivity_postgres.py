"""Compare shared ICMP observations with PostgreSQL; never switch UI reads or write data."""

from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.capture_server_connectivity import _encode, capture_current, destination_status
from scripts.database.import_server_connectivity import build_catalog
from scripts.database.import_firewall_cache import DatabaseProgress, ImportErrorSafe, _database_error
from scripts.database.sync_server_connectivity import _attempt_content, _state
from services.operational_postgres import _identity


def compare_observations(cache_rows, database_rows, now):
    """Freeze times are not measurement times; compare only matching server identities."""
    local = {row[:3]: row for row in cache_rows}
    present = [row[:-1] for row in database_rows if row[-1]]
    remote = {row[:3]: row for row in present}
    if len(local) != len(cache_rows) or len(remote) != len(present):
        raise ImportErrorSafe('Identidades repetidas; comparacao bloqueada.')
    counts = Counter({key: 0 for key in (
        'mesma_tentativa_e_evidencia', 'cache_mais_novo', 'banco_mais_novo',
        'conflito_na_mesma_tentativa', 'conflito_na_mesma_confirmacao',
        'ip_divergente', 'ausentes_no_banco', 'presentes_no_banco_fora_da_captura',
        'status_confirmados_iguais', 'status_diferentes_com_cache_mais_novo',
        'tentativa_banco_ate_60s', 'tentativa_banco_acima_60s',
    )})
    lag = []
    for key, incoming in local.items():
        stored = remote.get(key)
        if stored is None:
            counts['ausentes_no_banco'] += 1
            continue
        if incoming[3] != stored[3]:
            counts['ip_divergente'] += 1
            continue
        age = (now - stored[5]).total_seconds()
        counts['tentativa_banco_ate_60s' if 0 <= age <= 60 else 'tentativa_banco_acima_60s'] += 1
        if incoming[7] is not None and incoming[7] == stored[7]:
            counts['status_confirmados_iguais'] += 1
        if incoming[8] is not None and incoming[8] == stored[8] and incoming[7:10] != stored[7:10]:
            counts['conflito_na_mesma_confirmacao'] += 1
        if incoming[5] == stored[5]:
            counts['mesma_tentativa_e_evidencia' if _attempt_content(incoming) == _attempt_content(stored)
                   else 'conflito_na_mesma_tentativa'] += 1
        elif incoming[5] > stored[5]:
            counts['cache_mais_novo'] += 1
            lag.append((incoming[5] - stored[5]).total_seconds())
            if incoming[7] != stored[7]:
                counts['status_diferentes_com_cache_mais_novo'] += 1
        else:
            counts['banco_mais_novo'] += 1
    counts['presentes_no_banco_fora_da_captura'] = len(remote.keys() - local.keys())
    blocked = ('conflito_na_mesma_tentativa', 'conflito_na_mesma_confirmacao', 'ip_divergente',
               'ausentes_no_banco', 'presentes_no_banco_fora_da_captura')
    return {
        'servidores_na_captura': len(local), 'registros_presentes_no_banco': len(remote),
        'registros_historicos_preservados': len(database_rows) - len(present),
        'comparacao': dict(counts),
        'defasagem_maxima_banco_para_cache_segundos': round(max(lag), 3) if lag else 0,
        'sem_divergencias_estruturais_ou_conflitos': not any(counts[key] for key in blocked),
        'snapshot_atomico_entre_cache_e_banco': False,
    }


def inspect(connection, catalog):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        _identity(cursor)
        initial, marker, rows = _state(cursor)
        destination = destination_status(cursor, catalog.payload)
        comparison = compare_observations(
            catalog.rows['conectividade_servidores'], rows, datetime.now(timezone.utc))
        return {
            **comparison, 'destino': destination,
            'ultima_captura_sincronizada': marker[1].isoformat() if marker else None,
            'fonte_inicial_compativel': initial[:2] == catalog.rows['fontes_conectividade_servidores'][0][:2],
        }


def main(argv=None):
    import argparse
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    progress = DatabaseProgress(phase='leitura_captura')
    try:
        if os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL':
            raise ImportErrorSafe('Execute a conferencia SQL somente no Rigel.')
        catalog = build_catalog(_encode(capture_current()))
        from services.operational_postgres import connect_collector
        progress.phase = 'conexao'
        with connect_collector(read_only=True) as connection:
            progress.phase = 'conferencia_somente_leitura'
            report = inspect(connection, catalog)
        from services.server_connectivity_reader import enabled as reader_enabled
        print(json.dumps({
            'modo': 'auditoria_cache_e_postgresql_somente_leitura',
            'auditado_em_utc': datetime.now(timezone.utc).isoformat(), **report,
            'origem_atual_das_telas_alterada': False,
            'leitura_postgresql_habilitada_nas_telas': reader_enabled(),
            'fonte_efetiva_por_tela_auditada': False,
            'coletor_executado': False, 'hardware_consultado': False,
            'postgresql_acessado': True, 'arquivos_modificados': False,
            'identidades_ips_e_credenciais_exportados': False,
        }, indent=2, ensure_ascii=True, allow_nan=False))
        return 0
    except Exception as error:
        # Do not print arbitrary capture/SQL exception messages or row values.
        print(str(_database_error(progress.phase, error)), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
