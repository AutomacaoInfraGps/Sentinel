"""Rehearse closed firmware history in an existing private restored database, always rolling back data."""

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database import postgresql_backup as recovery
from scripts.database import simulate_switch_update_jobs as simulation
from services import switch_update_jobs_repository as repository
from core.secret_store import DpapiLocalMachineProtector

DDL = ROOT / 'scripts/database/sql/051_switch_update_jobs_repository.sql'
ALLOWED_DATABASE = re.compile(r'(?:sentinel_restorecheck_[0-9]{8}_[0-9]{12}|sentinel_switch_jobs_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3})')
TABLE_COLUMNS = {
    'switch_update_jobs_runtime': {'id', 'version', 'revisao', 'last_attempt_id', 'digest_inicial', 'criado_em'},
    **{table: set(repository.COLUMNS[group]) for group, table in repository.TABLES.items()},
}


class JobsMachineProtector(DpapiLocalMachineProtector):
    # Match the existing scheduler's entropy and machine/user compatibility; never instantiate its worker.
    _ENTROPY = b'ATT-Switches/scheduler/v0.1'


def isolated_database(database):
    if not isinstance(database, str) or not ALLOWED_DATABASE.fullmatch(database):
        raise repository.SwitchJobsError('dados_invalidos')
    return database


def identity(cursor, database):
    isolated_database(database)
    recovery.identity(cursor, database=database, user='sentinel_admin', admin=True)
    cursor.execute('''SELECT pg_get_userbyid(datdba),
        EXISTS(SELECT 1 FROM aclexplode(COALESCE(datacl,acldefault('d',datdba)))
               WHERE grantee=0 AND privilege_type='CONNECT')
        FROM pg_database WHERE datname=current_database()''')
    if cursor.fetchone() != ('sentinel_admin', False):
        raise repository.SwitchJobsError('conflito')


def connect_admin(connect, database, password, *, read_only=False, autocommit=False):
    isolated_database(database)
    return connect(host='127.0.0.1', port=5433, dbname=database, user='sentinel_admin',
                   password=password, connect_timeout=5, autocommit=autocommit,
                   options='-c search_path=pg_catalog' + (' -c default_transaction_read_only=on' if read_only else ''))


def schema_state(cursor):
    cursor.execute('''SELECT table_name,column_name FROM information_schema.columns
        WHERE table_schema='operacional' AND table_name=ANY(%s)''', (list(TABLE_COLUMNS),))
    found = {}
    for table, column in cursor.fetchall():
        found.setdefault(table, set()).add(column)
    if not found:
        return 'ausente'
    if found != TABLE_COLUMNS:
        raise repository.SwitchJobsError('conflito')
    cursor.execute("SELECT to_regprocedure('operacional.next_switch_update_attempt_id()') IS NOT NULL")
    if cursor.fetchone() != (True,):
        raise repository.SwitchJobsError('conflito')
    for table in TABLE_COLUMNS:
        cursor.execute('SELECT count(*) FROM operacional.' + table)
        if cursor.fetchone() != (0,):
            raise repository.SwitchJobsError('conflito')
    return 'vazio_compativel'


def prepare_schema(connect, database, password, progress):
    with connect_admin(connect, database, password, autocommit=True) as connection:
        with connection.cursor() as cursor:
            progress['stage'] = 'identidade_isolada'
            identity(cursor, database)
            progress['stage'] = 'escritores_isolados'
            cursor.execute('SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid()')
            if cursor.fetchone() != (0,):
                raise repository.SwitchJobsError('conflito')
            progress['stage'] = 'conferencia_schema'
            applied = schema_state(cursor) == 'ausente'
            if applied:
                sql = DDL.read_text(encoding='utf-8')
                if not sql.startswith('\\set ON_ERROR_STOP on\n'):
                    raise repository.SwitchJobsError('dados_invalidos')
                progress['stage'] = 'ddl_isolado'
                cursor.execute(sql.split('\n', 1)[1], prepare=False)
                while cursor.nextset():
                    pass
                progress['stage'] = 'conferencia_schema_pos_ddl'
                if schema_state(cursor) != 'vazio_compativel':
                    raise repository.SwitchJobsError('conflito')
            return applied


def fingerprints(connect, database, password):
    with connect_admin(connect, database, password, read_only=True) as connection:
        with connection.cursor() as cursor:
            recovery.begin_read(cursor)
            identity(cursor, database)
            return recovery.table_fingerprints(cursor)


def rollback_factory(connect, database, password, last_attempt_id, checks):
    @contextmanager
    def transaction(*, read_only=False):
        connection = connect_admin(connect, database, password, read_only=read_only)
        try:
            if connection.autocommit is not False:
                raise repository.SwitchJobsError('conflito')
            yield connection
            if not read_only:
                # Probe the native transactional allocator while the initialized rows still exist.
                with connection.cursor() as cursor:
                    cursor.execute('SELECT operacional.next_switch_update_attempt_id()')
                    if cursor.fetchone() != (last_attempt_id + 1,):
                        raise repository.SwitchJobsError('conflito')
                    checks['counter'] = True
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()
    return transaction


def reference_verifier(prepared, protector):
    # Isolated ephemeral DPAPI proof, never the application's vault or plaintext SQL columns.
    expected = dict(prepared.usernames)
    protected = {ref: protector.protect(value) for ref, value in expected.items()}
    def verify(refs):
        return (set(refs) == set(protected)
                and all(protector.unprotect(protected[ref]) == expected[ref] for ref in refs))
    return verify


def rehearse(database, source_path, connect, password, protector, progress=None, *, prepared=None):
    progress = progress if progress is not None else {}
    isolated_database(database)
    progress['stage'] = 'leitura_fonte'
    prepared = prepared if prepared is not None else simulation.read_history(source_path)
    progress['stage'] = 'dpapi_em_memoria'
    references = reference_verifier(prepared, protector)
    schema_applied = prepare_schema(connect, database, password, progress)
    progress['stage'] = 'captura_tabelas_isoladas'
    before = fingerprints(connect, database, password)
    checks = {'counter': False}
    factory = rollback_factory(connect, database, password, prepared.payload['last_attempt_id'], checks)
    repo = repository.SwitchUpdateJobsRepository(connection_factory=factory,
            identity_validator=lambda cursor: identity(cursor, database))
    progress['stage'] = 'carga_revertida'
    saved = repo.initialize(prepared.payload,
        verify_source=lambda: simulation.read_history(source_path).source_fingerprint == prepared.source_fingerprint,
        verify_references=references)
    if saved.payload != prepared.payload or not checks['counter']:
        raise repository.SwitchJobsError('conflito')
    progress['stage'] = 'conferencia_rollback'
    with connect_admin(connect, database, password, read_only=True) as connection:
        with connection.cursor() as cursor:
            recovery.begin_read(cursor)
            identity(cursor, database)
            schema_state(cursor)
    progress['stage'] = 'comparacao_tabelas_anteriores'
    if fingerprints(connect, database, password) != before:
        raise repository.SwitchJobsError('conflito')
    return {**prepared.summary(), 'modo': 'ensaio_historico_firmware_sql_revertido',
            'postgresql_acessado': True, 'banco_isolado': database,
            'schema_sql_aplicado': schema_applied, 'schema_sql_confirmado': True,
            'schema_somente_no_banco_isolado': True,
            'modelo_normalizado_confere': True, 'rollback_confirmado': True,
            'commit_dados_executado': False, 'contador_transacional_conferido': True,
            'tabelas_anteriores_preservadas': True,
            'dpapi_maquina_em_memoria_conferido': True, 'cofre_producao_alterado': False,
            'web_e_worker_alterados': False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--isolated-db', required=True)
    parser.add_argument('--source', type=Path, default=simulation.source.DATABASE)
    args = parser.parse_args(argv)
    password = None
    progress = {'stage': 'validacao_destino'}
    try:
        recovery.runtime_guard()
        isolated_database(args.isolated_db)
        progress['stage'] = 'leitura_fonte'
        prepared = simulation.read_history(args.source)
        import psycopg
        progress['stage'] = 'senha_sql_admin'
        password = recovery.admin_password(gui=True)
        progress['stage'] = 'dpapi_em_memoria'
        protector = JobsMachineProtector()
        report = rehearse(args.isolated_db, args.source, psycopg.connect, password, protector,
                          progress, prepared=prepared)
        print(json.dumps(report, ensure_ascii=True, indent=2))
        return 0
    except Exception as error:
        sqlstate = getattr(error, 'sqlstate', None)
        print(json.dumps({'modo': 'ensaio_historico_firmware_nao_confirmado',
                          'etapa': progress['stage'],
                          'codigo': error.code if isinstance(error, repository.SwitchJobsError) else 'indisponivel',
                          'sqlstate': sqlstate if isinstance(sqlstate, str) and re.fullmatch('[0-9A-Z]{5}', sqlstate) else None,
                          'backend_alterado': False, 'jobs_executados': False,
                          'orientacao': 'Envie este retorno. Nao aplicar carga em producao.'}))
        return 1
    finally:
        password = None


if __name__ == '__main__':
    raise SystemExit(main())
