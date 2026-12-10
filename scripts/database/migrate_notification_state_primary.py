"""Explicit SQL-only cutover preparation; default is local simulation, not migration."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import notification_state_primary as primary
from services import operational_notification_state as shadow


def initialize(connection, snapshot):
    """Called only with web stopped; commit owned by connection context."""
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
        cursor.execute("SET LOCAL lock_timeout='2s'")
        cursor.execute("SET LOCAL statement_timeout='10s'")
        shadow._identity(cursor)
        cursor.execute('SELECT pg_try_advisory_xact_lock(%s,%s)', shadow.BOOTSTRAP_LOCK)
        if cursor.fetchone() != (True,):
            raise ValueError('Sincronizacao concorrente.')
        cursor.execute('LOCK TABLE operacional.estado_sino_migracao IN ROW EXCLUSIVE MODE')
        cursor.execute('LOCK TABLE operacional.estado_sino_usuarios IN ROW EXCLUSIVE MODE')
        for table in ('estado_sino_migracao', 'estado_sino_usuarios'):
            cursor.execute('SELECT count(*) FROM operacional.' + table)
            if cursor.fetchone() != (0,):
                raise ValueError('Destino ja preenchido; nao repetir.')
        cursor.execute(shadow.SOURCE_SQL + ' FOR UPDATE', (shadow.SOURCE_ID,))
        source = cursor.fetchone()
        cursor.execute(shadow.MARKER_SQL, (shadow.SOURCE_ID,))
        marker = cursor.fetchone()
        content = shadow._read_content(cursor)
        shadow._validate_database(source, marker, content, snapshot)
        if content != (snapshot.catalog.users, snapshot.catalog.marks):
            raise ValueError('Espelho ainda nao acompanha o JSON; nao ativar.')
        shadow.verify_current(snapshot)
        states = json.loads(shadow.SOURCE_PATH.read_text(encoding='utf-8-sig'))['users']
        for username, state in states.items():
            primary._validate(username, state)
            cursor.execute('INSERT INTO operacional.estado_sino_usuarios (usuario,estado) VALUES (%s,%s::jsonb)',
                           (username, json.dumps(state, ensure_ascii=True)))
        cursor.execute('SELECT usuario,estado FROM operacional.estado_sino_usuarios')
        if dict(cursor.fetchall()) != states:
            raise ValueError('Conferencia posterior divergente.')
        shadow.verify_current(snapshot)
        cursor.execute('INSERT INTO operacional.estado_sino_migracao (id,digest_inicial) VALUES (1,%s)',
                       (snapshot.catalog.digest,))
    return len(states)


def inspect(connection):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        shadow._identity(cursor)
        primary._require_activation(cursor)
        cursor.execute('SELECT usuario,estado FROM operacional.estado_sino_usuarios')
        states = cursor.fetchall()
        for username, state in states:
            primary._validate(username, state)
    return {'usuarios': len(states),
            'marcas_vistas': sum(len(state.get('seen_ids', [])) for _, state in states),
            'marcas_dispensadas': sum(len(state.get('dismissed_ids', [])) for _, state in states)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true')
    mode.add_argument('--check-database', action='store_true')
    parser.add_argument('--web-stopped', action='store_true', help='Operator confirms web and native writers are stopped.')
    parser.add_argument('--expected-digest')
    args = parser.parse_args(argv)
    try:
        if not shadow.allowed_runtime():
            raise ValueError()
        if args.check_database:
            from services.operational_postgres import connect_collector
            with connect_collector(read_only=True) as connection:
                report = {'modo': 'conferencia_sql_somente_leitura', **inspect(connection), 'postgresql_acessado': True}
        else:
            if primary.enabled():
                raise ValueError('Backend SQL ja selecionado; nao importar JSON.')
            snapshot = shadow.read_current_snapshot()
            report = {'modo': 'simulacao_sem_banco', 'digest_carga': snapshot.catalog.digest,
                      'usuarios': len(snapshot.catalog.users), 'marcas': len(snapshot.catalog.marks),
                      'postgresql_acessado': False}
            if args.apply:
                if not args.web_stopped or args.expected_digest != snapshot.catalog.digest:
                    raise ValueError()
                from services.operational_postgres import connect_collector
                with shadow._InterprocessFileLock(shadow.LOCK_PATH, timeout=1):
                    with connect_collector() as connection:
                        initialize(connection, snapshot)
                report.update(modo='carga_sql_primaria_confirmada', postgresql_acessado=True)
        print(json.dumps({**report, 'configuracao_alterada': False, 'arquivo_local_modificado': False,
                          'usuarios_ids_e_datas_exportados': False}, indent=2))
        return 0
    except Exception:
        print(json.dumps({'modo': 'operacao_nao_confirmada', 'erro': 'Confira contexto, migracao, digest e estado SQL. Nao repetir carga sem conferencia.'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
