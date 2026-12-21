"""Manual connectivity sync; preserve initial provenance and absent rows, never query equipment."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.capture_server_connectivity import CaptureError, SOURCE, _encode, capture_current, destination_status, summary
from scripts.database.import_server_connectivity import SOURCE_COLUMNS, OBSERVATION_COLUMNS, LOCK, build_catalog
from scripts.database.import_firewall_cache import DatabaseProgress, ImportErrorSafe, _database_error
from services.operational_postgres import _identity

SOURCE_TABLE = 'fontes_conectividade_servidores'
DATA_TABLE = 'conectividade_servidores'
MARKER_TABLE = 'sincronizacoes_conectividade_servidores'
MARKER_COLUMNS = SOURCE_COLUMNS[1:]
BLOCKED = ('base_inicial_divergente', 'captura_mais_antiga', 'conflito_mesmo_horario',
           'servidores_com_tentativa_mais_antiga', 'servidores_com_conflito_na_mesma_tentativa',
           'servidores_com_confirmacao_regredida', 'servidores_com_conflito_na_mesma_confirmacao',
           'servidores_com_ip_alterado_sem_confirmacao')


def _marker(catalog):
    return catalog.rows[SOURCE_TABLE][0][1:]


def _state(cursor):
    cursor.execute('SELECT ' + ','.join(SOURCE_COLUMNS) + ' FROM operacional.' + SOURCE_TABLE + ' WHERE id=%s', (SOURCE,))
    initial = cursor.fetchone()
    if initial is None or initial[:2] != (SOURCE, 1):
        raise ImportErrorSafe('Carga inicial de conectividade ausente ou incompativel.')
    cursor.execute('SELECT ' + ','.join(MARKER_COLUMNS) + ' FROM operacional.' + MARKER_TABLE + ' WHERE fonte_id=%s', (SOURCE,))
    marker = cursor.fetchone()
    columns = ','.join('host(ip)' if column == 'ip' else column for column in OBSERVATION_COLUMNS)
    cursor.execute('SELECT ' + columns + ',presente_na_captura FROM operacional.' + DATA_TABLE + ' WHERE fonte_id=%s', (SOURCE,))
    rows = tuple(sorted(cursor.fetchall()))
    if not rows:
        raise ImportErrorSafe('Observacoes SQL vazias; sincronizacao nao substitui carga inicial.')
    return initial, marker, rows


def _attempt_content(row):
    # A new freeze timestamp does not change the evidence of an existing attempt.
    return (*row[:4], *row[5:])


def _report(state, catalog, destination):
    initial, marker, rows = state
    source = catalog.rows[SOURCE_TABLE][0]
    incoming = catalog.rows[DATA_TABLE]
    active = tuple(row[:-1] for row in rows if row[-1])
    equal = active == incoming
    previous = marker or initial[1:]
    initial_required = marker is None and source != initial
    initial_bad = marker is None and not initial_required and (not equal or any(not row[-1] for row in rows))
    old_rows = {row[:3]: row for row in rows}
    older = conflict = regressed = confirmed_conflict = moved_unknown = 0
    for row in incoming:
        old = old_rows.get(row[:3])
        if old is None:
            continue
        older += row[5] < old[5]
        conflict += row[5] == old[5] and (not old[-1] or _attempt_content(row) != _attempt_content(old[:-1]))
        regressed += old[8] is not None and (row[8] is None or row[8] < old[8])
        confirmed_conflict += row[8] is not None and row[8] == old[8] and (row[7], row[9]) != (old[7], old[9])
        moved_unknown += row[3] != old[3] and not row[6]
    compatible = initial[:2] == source[:2]
    current = destination['destino_compativel'] and compatible and equal
    return {**destination, 'tabelas_conectividade_conferidas': True,
            'fonte_inicial_compativel': compatible,
            'banco_registros_preservados': len(rows), 'banco_registros_presentes': len(active),
            'ultima_captura_sincronizada': marker[1].isoformat() if marker else None,
            'inicializacao_exige_captura_inicial': initial_required,
            'base_inicial_divergente': initial_bad,
            'captura_mais_antiga': source[2] < previous[1],
            'conflito_mesmo_horario': source[2] == previous[1] and catalog.digest != previous[5],
            'servidores_com_tentativa_mais_antiga': older,
            'servidores_com_conflito_na_mesma_tentativa': conflict,
            'servidores_com_confirmacao_regredida': regressed,
            'servidores_com_conflito_na_mesma_confirmacao': confirmed_conflict,
            'servidores_com_ip_alterado_sem_confirmacao': moved_unknown,
            'conteudo_atual_confere': current,
            'conteudo_ja_sincronizado': current and marker == _marker(catalog)}


def inspect_catalog(connection, catalog):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        _identity(cursor)
        state = _state(cursor)
        return _report(state, catalog, destination_status(cursor, catalog.payload))


def write_catalog(connection, catalog, *, progress=None):
    progress = progress or DatabaseProgress()
    with connection.cursor() as cursor:
        progress.phase = 'validacao_destino'
        cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
        cursor.execute("SET LOCAL lock_timeout='5s'")
        cursor.execute("SET LOCAL statement_timeout='30s'")
        _identity(cursor)
        from services.server_observation_write_guard import require_legacy_writer
        require_legacy_writer(cursor)
        cursor.execute('SELECT pg_try_advisory_xact_lock(%s,%s)', LOCK)
        if cursor.fetchone() != (True,):
            raise ImportErrorSafe('Outra carga ou sincronizacao de conectividade em andamento.')
        progress.phase = 'bloqueio_cadastros'
        for table in ('regionais', 'servidores'):
            cursor.execute('LOCK TABLE operacional.' + table + ' IN SHARE MODE')
        progress.phase = 'bloqueio_fonte_inicial'
        # The initial source is immutable to the collector; SELECT permits ACCESS SHARE, not SHARE.
        cursor.execute('LOCK TABLE operacional.' + SOURCE_TABLE + ' IN ACCESS SHARE MODE')
        progress.phase = 'bloqueio_sincronizacao'
        for table in (DATA_TABLE, MARKER_TABLE):
            cursor.execute('LOCK TABLE operacional.' + table + ' IN ROW EXCLUSIVE MODE')
        progress.phase = 'validacao_destino'
        state = _state(cursor)
        destination = destination_status(cursor, catalog.payload)
        report = _report(state, catalog, destination)
        if not report['destino_compativel'] or not report['fonte_inicial_compativel']:
            raise ImportErrorSafe('Destino divergente. Fonte inicial e vinculos existentes preservados.')
        if report['inicializacao_exige_captura_inicial']:
            raise ImportErrorSafe('Primeira sincronizacao exige a captura congelada da carga inicial conferida.')
        if any(report[key] for key in BLOCKED):
            raise ImportErrorSafe('Captura, tentativa ou confirmacao antiga, conflitante ou base divergente. Banco preservado.')
        if _marker(catalog)[1] > datetime.now(timezone.utc):
            raise ImportErrorSafe('Captura de conectividade com horario futuro.')
        if report['conteudo_ja_sincronizado']:
            return 'ja_sincronizado'
        progress.phase = 'sincronizacao_conectividade_servidores'
        if not report['conteudo_atual_confere']:
            cursor.execute('UPDATE operacional.' + DATA_TABLE + ' SET presente_na_captura=false, '
                           'atualizado_em=CURRENT_TIMESTAMP WHERE fonte_id=%s AND presente_na_captura', (SOURCE,))
            placeholders = ','.join('%s::inet' if column == 'ip' else '%s' for column in OBSERVATION_COLUMNS)
            assignments = ','.join(column + '=EXCLUDED.' + column for column in OBSERVATION_COLUMNS[3:])
            sql = ('INSERT INTO operacional.' + DATA_TABLE + ' (' + ','.join(OBSERVATION_COLUMNS) +
                   ',presente_na_captura,atualizado_em) VALUES (' + placeholders +
                   ',true,CURRENT_TIMESTAMP) ON CONFLICT (fonte_id,codigo_regional,id_origem) '
                   'DO UPDATE SET ' + assignments + ',presente_na_captura=true,atualizado_em=CURRENT_TIMESTAMP')
            for row in catalog.rows[DATA_TABLE]:
                cursor.execute(sql, row)
        cursor.execute('INSERT INTO operacional.' + MARKER_TABLE + ' (fonte_id,' + ','.join(MARKER_COLUMNS) + ') '
                       'VALUES (' + ','.join(['%s'] * (len(MARKER_COLUMNS) + 1)) + ') '
                       'ON CONFLICT (fonte_id) DO UPDATE SET ' +
                       ','.join(column + '=EXCLUDED.' + column for column in MARKER_COLUMNS) + ',sincronizado_em=CURRENT_TIMESTAMP',
                       (SOURCE, *_marker(catalog)))
        progress.phase = 'conferencia_final'
        if not _report(_state(cursor), catalog, destination)['conteudo_ja_sincronizado']:
            raise ImportErrorSafe('Conferencia final de conectividade divergente. Transacao cancelada.')
        return 'sincronizado'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument('--source', type=Path, help='Captura congelada revisada.')
    sources.add_argument('--current', action='store_true', help='Confere o cache atual contra SQL, sem gravar.')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--expected-digest')
    args = parser.parse_args(argv)
    progress = DatabaseProgress(phase='leitura_captura')
    try:
        if os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL':
            raise ImportErrorSafe('Execute a operacao SQL somente no Rigel.')
        if args.current:
            if args.apply:
                raise ImportErrorSafe('--current e somente leitura; gravacao manual exige --source congelado.')
            catalog = build_catalog(_encode(capture_current()))
        else:
            raw = args.source.read_bytes()
            catalog = build_catalog(raw)
            if args.source.read_bytes() != raw:
                raise CaptureError('Captura mudou durante a leitura.')
        if args.apply and args.expected_digest != catalog.digest:
            raise CaptureError('Gravacao exige o digest exato da captura revisada.')
        from services.operational_postgres import connect_collector

        result = summary(catalog.payload)
        if args.current:
            from services.operational_server_connectivity import automatic_enabled

            result['sincronizacao_automatica_conectividade'] = automatic_enabled()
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
    except (CaptureError, ImportErrorSafe) as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(str(_database_error(progress.phase, exc)), file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
