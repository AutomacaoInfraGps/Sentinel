"""Rehearse Access Review history in a NEW private PostgreSQL database; roll back all rows."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database import postgresql_backup as recovery
from scripts.database import simulate_access_review_history as simulation
from services import access_review_history_repository as repository

DDL = ROOT / 'scripts/database/sql/052_access_review_history_repository.sql'
DATABASE = re.compile(r'sentinel_access_review_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}')
TABLE_COLUMNS = {
    'access_review_history_runtime': {'id', 'version', 'revisao', 'last_admission_order',
                                     'digest_inicial', 'criado_em'},
    **{table: set(repository.COLUMNS[group]) for group, table in repository.TABLES.items()},
}


def require(condition):
    if condition is not True:
        raise repository.AccessReviewHistoryError('conflito')


def isolated_name(database):
    if not isinstance(database, str) or not DATABASE.fullmatch(database):
        raise repository.AccessReviewHistoryError('dados_invalidos')
    return database


def connect_admin(connect, database, password, *, read_only=False, autocommit=False):
    isolated_name(database)
    return connect(host='127.0.0.1', port=5433, dbname=database, user='sentinel_admin',
                   password=password, connect_timeout=5, autocommit=autocommit,
                   options='-c search_path=pg_catalog' +
                           (' -c default_transaction_read_only=on' if read_only else ''))


def identity(cursor, database):
    isolated_name(database)
    recovery.identity(cursor, database=database, user='sentinel_admin', admin=True)
    cursor.execute('''SELECT pg_get_userbyid(datdba),
        EXISTS(SELECT 1 FROM aclexplode(COALESCE(datacl,acldefault('d',datdba)))
               WHERE grantee=0 AND privilege_type='CONNECT')
        FROM pg_database WHERE datname=current_database()''')
    require(cursor.fetchone() == ('sentinel_admin', False))


def empty_schema(cursor):
    cursor.execute('''SELECT table_name,column_name FROM information_schema.columns
        WHERE table_schema='operacional' ORDER BY table_name,column_name''')
    found = {}
    for table, column in cursor.fetchall():
        found.setdefault(table, set()).add(column)
    require(found == TABLE_COLUMNS)
    for table in TABLE_COLUMNS:
        cursor.execute('SELECT count(*) FROM operacional.' + table)
        require(cursor.fetchone() == (0,))


def create_database(connect, password, progress):
    # No caller-supplied target: production and existing databases cannot be reused.
    from psycopg import sql
    now = datetime.now(timezone.utc)
    database = isolated_name('sentinel_access_review_rehearsal_' +
        now.strftime('%Y%m%d_%H%M%S_') + f'{now.microsecond // 1000:03d}')
    progress['stage'] = 'criacao_banco_isolado'
    with connect(host='127.0.0.1', port=5433, dbname='sentinel', user='sentinel_admin',
                 password=password, connect_timeout=5, autocommit=True,
                 options='-c search_path=pg_catalog') as connection:
        with connection.cursor() as cursor:
            recovery.identity(cursor, database='sentinel', user='sentinel_admin', admin=True)
            cursor.execute(sql.SQL('CREATE DATABASE {} OWNER sentinel_admin TEMPLATE template0 '
                                  'ALLOW_CONNECTIONS false').format(sql.Identifier(database)))
            progress['database'] = database
            progress['stage'] = 'restricao_acesso'
            cursor.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(database)))
            cursor.execute(sql.SQL('ALTER DATABASE {} ALLOW_CONNECTIONS true').format(sql.Identifier(database)))
    return database


def prepare_schema(connect, database, password):
    with connect_admin(connect, database, password, autocommit=True) as connection:
        with connection.cursor() as cursor:
            identity(cursor, database)
            cursor.execute('SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() '
                           'AND pid<>pg_backend_pid()')
            require(cursor.fetchone() == (0,))
            cursor.execute('CREATE SCHEMA operacional AUTHORIZATION sentinel_owner')
            cursor.execute('GRANT USAGE ON SCHEMA operacional TO sentinel_collector')
            sql = DDL.read_text(encoding='utf-8')
            require(sql.startswith('\\set ON_ERROR_STOP on\n'))
            cursor.execute(sql.split('\n', 1)[1], prepare=False)
            while cursor.nextset():
                pass
            empty_schema(cursor)


def rollback_factory(connect, database, password):
    @contextmanager
    def transaction(*, read_only=False):
        connection = connect_admin(connect, database, password, read_only=read_only)
        try:
            require(connection.autocommit is False)
            yield connection
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()
    return transaction


def exercise(prepared, factory, validator, verify_sources):
    repo = repository.AccessReviewHistoryRepository(connection_factory=factory, identity_validator=validator)
    saved = repo.initialize(prepared.payload, verify_sources=verify_sources)
    require(saved.payload == prepared.payload)
    # A fresh connection must see the authority uninitialized after rollback.
    try:
        repo.read()
    except repository.AccessReviewHistoryError as error:
        require(error.code == 'nao_inicializado')
    else:
        raise repository.AccessReviewHistoryError('conflito')


def rehearse(connect, password, prepared, source_root, progress):
    database = create_database(connect, password, progress)
    progress['stage'] = 'schema_isolado'
    prepare_schema(connect, database, password)
    progress['stage'] = 'carga_e_releitura_revertidas'

    def collector(cursor):
        identity(cursor, database)
        cursor.execute('SET LOCAL ROLE sentinel_collector')
        cursor.execute('SELECT current_user')
        require(cursor.fetchone() == ('sentinel_collector',))

    exercise(prepared, rollback_factory(connect, database, password), collector,
             lambda: simulation.read_history(source_root).source_fingerprint == prepared.source_fingerprint)
    progress['stage'] = 'conferencia_rollback'
    with connect_admin(connect, database, password, read_only=True) as connection:
        with connection.cursor() as cursor:
            recovery.begin_read(cursor)
            identity(cursor, database)
            empty_schema(cursor)
    return {**prepared.summary(), 'modo': 'ensaio_historico_revisao_acessos_sql_revertido',
            'postgresql_acessado': True, 'banco_isolado': database,
            'schema_sql_aplicado': True, 'schema_somente_no_banco_isolado': True,
            'payloads_integrais_relegidos_conferem': True,
            'permissoes_collector_exercitadas': True,
            'rollback_confirmado': True, 'commit_dados_executado': False,
            'autoridade_isolada_vazia_confirmada': True,
            'banco_isolado_mantido': True, 'web_e_worker_alterados': False,
            'documentos_e_manifests_migrados': False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=simulation.source.DATA_ROOT)
    parser.add_argument('--expected-digest', required=True)
    args = parser.parse_args(argv)
    progress, password = {'stage': 'ambiente'}, None
    try:
        recovery.runtime_guard()
        progress['stage'] = 'conferencia_fontes'
        require(re.fullmatch('[0-9a-f]{64}', args.expected_digest) is not None)
        prepared = simulation.read_history(args.root)
        require(repository.public_digest(prepared.payload) == args.expected_digest)
        import psycopg
        progress['stage'] = 'senha_sql_admin'
        password = recovery.admin_password(gui=True)
        print(json.dumps(rehearse(psycopg.connect, password, prepared, args.root, progress),
                         indent=2, ensure_ascii=True))
        return 0
    except Exception as error:
        sqlstate = getattr(error, 'sqlstate', None)
        report = {'modo': 'ensaio_revisao_acessos_nao_confirmado', 'etapa': progress['stage'],
            'codigo': error.code if isinstance(error, repository.AccessReviewHistoryError) else 'indisponivel',
            'sqlstate': sqlstate if isinstance(sqlstate, str) and re.fullmatch('[0-9A-Z]{5}', sqlstate) else None,
            'backend_alterado': False, 'jobs_executados': False, 'automate_acionado': False,
            'orientacao': 'Envie este retorno. Preserve o banco isolado; nao aplicar carga em producao.'}
        if 'database' in progress:
            report['banco_isolado'] = progress['database']
        print(json.dumps(report, ensure_ascii=True))
        return 1
    finally:
        password = None


if __name__ == '__main__':
    raise SystemExit(main())
