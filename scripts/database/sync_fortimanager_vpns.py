"""Sincronizacao manual FM; cache atual somente leitura, sem coletor ou mudanca nas telas."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.capture_fortimanager_vpns import CaptureError, SOURCE, capture, encode, summary
from scripts.database.import_fortimanager_vpns import (
    SOURCE_COLUMNS, VPN_COLUMNS, LOCK, build_catalog, _destination, _identity,
)
from scripts.database.import_firewall_cache import DatabaseProgress, ImportErrorSafe, _database_error

SOURCE_TABLE = 'fontes_vpns_fortimanager'
DATA_TABLE = 'vpns_fortimanager'
MARKER_TABLE = 'sincronizacoes_vpns_fortimanager'
MARKER_COLUMNS = ('capturado_em', 'coletado_em', 'digest_carga', 'projecao_sha256', 'quantidade_vpns')
BLOCKED = ('inicializacao_exige_captura_inicial', 'base_inicial_divergente',
           'captura_mais_antiga', 'coleta_mais_antiga', 'conflito_na_mesma_coleta',
           'conflito_mesmo_horario', 'tentativas_regredidas_ou_conflitantes')


def read_current_catalog():
    return build_catalog(encode(capture((ROOT / 'output/sentinel_operational_state.json').read_bytes(),
                                        (ROOT / 'estrutura_regionais.json').read_bytes())))


def _marker(catalog):
    source = catalog.rows[SOURCE_TABLE][0]
    return (source[5], catalog.rows[DATA_TABLE][0][10], catalog.digest, source[8], source[11])


def _state(cursor):
    cursor.execute('SELECT ' + ','.join(SOURCE_COLUMNS) + ' FROM operacional.' + SOURCE_TABLE + ' WHERE id=%s', (SOURCE,))
    initial = cursor.fetchone()
    if initial is None or initial[:2] != (SOURCE, 1):
        raise ImportErrorSafe('Carga inicial FortiManager ausente ou incompativel.')
    cursor.execute('SELECT ' + ','.join(MARKER_COLUMNS) + ' FROM operacional.' + MARKER_TABLE + ' WHERE fonte_id=%s', (SOURCE,))
    marker = cursor.fetchone()
    cursor.execute('SELECT ' + ','.join(VPN_COLUMNS) + ',presente_na_captura FROM operacional.' + DATA_TABLE + ' WHERE fonte_id=%s', (SOURCE,))
    rows = tuple(sorted(cursor.fetchall()))
    if not rows:
        raise ImportErrorSafe('Base FortiManager vazia; sincronizacao nao substitui carga inicial.')
    return initial, marker, rows


def _report(state, catalog, destination):
    initial, marker, rows = state
    source = catalog.rows[SOURCE_TABLE][0]
    incoming = catalog.rows[DATA_TABLE]
    active = tuple(row[:-1] for row in rows if row[-1])
    # A new freeze time is not a new device observation.
    evidence_equal = tuple(row[:-1] for row in active) == tuple(row[:-1] for row in incoming)
    old = {row[:5]: row for row in rows}
    conflicts = sum(row[10] < old[row[:5]][10] or
                    (row[10] == old[row[:5]][10] and row[:-1] != old[row[:5]][:-2])
                    for row in incoming if row[:5] in old)
    previous_capture = marker[0] if marker else initial[5]
    previous_collection = marker[1] if marker else max(row[10] for row in rows)
    initial_required = marker is None and source != initial
    return {**destination,
            'fonte_inicial_compativel': source[:5] == initial[:5],
            'inicializacao_exige_captura_inicial': initial_required,
            'base_inicial_divergente': marker is None and not initial_required and (
                active != incoming or len(active) != len(rows)),
            'captura_mais_antiga': source[5] < previous_capture,
            'coleta_mais_antiga': incoming[0][10] < previous_collection,
            'conflito_na_mesma_coleta': incoming[0][10] == previous_collection and not evidence_equal,
            'conflito_mesmo_horario': source[5] == previous_capture and catalog.digest != (marker[2] if marker else initial[9]),
            'tentativas_regredidas_ou_conflitantes': conflicts,
            'banco_registros_presentes': len(active), 'banco_registros_preservados': len(rows),
            'ultima_captura_sincronizada': marker[0].isoformat() if marker else None,
            'conteudo_atual_confere': active == incoming,
            'evidencia_atual_confere': evidence_equal,
            'conteudo_ja_sincronizado': marker == _marker(catalog) and active == incoming}


def inspect_catalog(connection, catalog):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        _identity(cursor)
        return _report(_state(cursor), catalog, _destination(cursor, catalog))


def write_catalog(connection, catalog, *, progress=None):
    progress = progress or DatabaseProgress()
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
        cursor.execute("SET LOCAL lock_timeout='5s'")
        cursor.execute("SET LOCAL statement_timeout='30s'")
        _identity(cursor)
        from services.vpn_observation_write_guard import require_legacy_vpn_writer
        require_legacy_vpn_writer(cursor)
        return write_catalog_in_transaction(cursor, catalog, progress=progress)


def write_catalog_in_transaction(cursor, catalog, *, progress=None, primary_bootstrap=False):
    """Use the caller's transaction/identity; never commit or reset its isolation."""
    progress = progress or DatabaseProgress()
    progress.phase = 'validacao_destino'
    cursor.execute('SELECT pg_try_advisory_xact_lock(%s,%s)', LOCK)
    if cursor.fetchone() != (True,):
        raise ImportErrorSafe('Outra carga ou sincronizacao FortiManager em andamento.')
    for table in ('regionais', SOURCE_TABLE):
        cursor.execute('LOCK TABLE operacional.' + table + ' IN ACCESS SHARE MODE')
    for table in (DATA_TABLE, MARKER_TABLE):
        cursor.execute('LOCK TABLE operacional.' + table + ' IN ROW EXCLUSIVE MODE')
    report = _report(_state(cursor), catalog, _destination(cursor, catalog))
    if not report['destino_compativel'] or not report['fonte_inicial_compativel']:
        raise ImportErrorSafe('Destino ou contexto FortiManager divergente. Banco preservado.')
    blocked = BLOCKED if not primary_bootstrap else tuple(key for key in BLOCKED if key not in
        {'inicializacao_exige_captura_inicial', 'base_inicial_divergente'})
    if any(report[key] for key in blocked):
        raise ImportErrorSafe('Captura antiga, conflitante ou inicializacao pendente. Banco preservado.')
    if _marker(catalog)[0] > datetime.now(timezone.utc):
        raise ImportErrorSafe('Captura futura. Banco preservado.')
    if report['conteudo_ja_sincronizado']:
        return 'ja_sincronizado'
    progress.phase = 'sincronizacao_vpns_fortimanager'
    cursor.execute('UPDATE operacional.' + DATA_TABLE + ' SET presente_na_captura=false, atualizado_em=CURRENT_TIMESTAMP WHERE fonte_id=%s AND presente_na_captura', (SOURCE,))
    assignments = ','.join(col + '=EXCLUDED.' + col for col in VPN_COLUMNS[5:])
    sql = ('INSERT INTO operacional.' + DATA_TABLE + ' (' + ','.join(VPN_COLUMNS)
           + ',presente_na_captura,atualizado_em) VALUES (' + ','.join(['%s'] * len(VPN_COLUMNS))
           + ',true,CURRENT_TIMESTAMP) ON CONFLICT (dispositivo_namespace,dispositivo_nome,vdom,tunel) DO UPDATE SET '
           + assignments + ',presente_na_captura=true,atualizado_em=CURRENT_TIMESTAMP')
    for row in catalog.rows[DATA_TABLE]:
        cursor.execute(sql, row)
    cursor.execute('INSERT INTO operacional.' + MARKER_TABLE + ' (fonte_id,' + ','.join(MARKER_COLUMNS)
                   + ') VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (fonte_id) DO UPDATE SET '
                   + ','.join(col + '=EXCLUDED.' + col for col in MARKER_COLUMNS)
                   + ',sincronizado_em=CURRENT_TIMESTAMP', (SOURCE, *_marker(catalog)))
    progress.phase = 'conferencia_final'
    final = _report(_state(cursor), catalog, _destination(cursor, catalog))
    if not final['conteudo_ja_sincronizado'] or not final['destino_compativel']:
        raise ImportErrorSafe('Conferencia final divergente. Transacao cancelada.')
    return 'sincronizado'

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument('--source', type=Path)
    sources.add_argument('--current', action='store_true')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--expected-digest')
    args = parser.parse_args(argv)
    progress = DatabaseProgress(phase='leitura_captura')
    try:
        if os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL':
            raise ImportErrorSafe('Execute a operacao SQL somente no Rigel.')
        if args.current:
            if args.apply:
                raise ImportErrorSafe('--current e somente leitura; gravacao exige captura congelada.')
            catalog = read_current_catalog()
        else:
            raw = args.source.read_bytes()
            catalog = build_catalog(raw)
            if args.source.read_bytes() != raw:
                raise CaptureError('Captura mudou durante a leitura.')
        if args.apply and args.expected_digest != catalog.digest:
            raise CaptureError('Gravacao exige o digest exato da captura revisada.')
        from services.operational_postgres import connect_collector
        result = summary(catalog.payload)
        progress.phase = 'conexao'
        with connect_collector(read_only=not args.apply) as connection:
            if args.apply:
                result['modo'] = write_catalog(connection, catalog, progress=progress)
            else:
                result.update(inspect_catalog(connection, catalog), modo='conferencia_sem_gravacao')
            progress.phase = 'finalizacao_transacao'
        result.update(postgresql_acessado=True, vinculos_sql_conferidos=True)
        print(json.dumps(result, indent=2, ensure_ascii=True, allow_nan=False))
        return 0
    except (CaptureError, ImportErrorSafe) as error:
        print(str(error), file=sys.stderr)
    except Exception as error:
        print(str(_database_error(progress.phase, error)), file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
