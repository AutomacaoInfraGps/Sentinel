"""Freeze schema-7 V1 and prove normalized SQL transport only in a new isolated DB."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from time import monotonic

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.audit_alertad_source import local_file, load_config
from services.alertad_v1_schema import COLUMNS, FOREIGN_KEYS

MAX_BYTES = 64 * 1024**2
MAX_ROWS = 100000
MAX_CELL = 4 * 1024**2
DATABASE = re.compile(r'sentinel_alertad_v1_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}')
TABLE_ORDER = ('events',) + tuple(name for name in COLUMNS if name != 'events')


class ModelError(ValueError):
    pass


def require(condition):
    if not condition:
        raise ModelError('dados_ou_contexto_nao_confirmados')


def scalar(value, kind, required):
    if value is None:
        require(not required)
    elif kind == 'INTEGER':
        require(type(value) is int and -(2**63) <= value < 2**63)
    else:
        require(type(value) is str and '\x00' not in value)
        require(len(value.encode('utf-8')) <= MAX_CELL)


def validate(bundle):
    require(type(bundle) is dict and set(bundle) == {'schema', 'tables', 'occurrence_highwater'})
    require(type(bundle['schema']) is int and bundle['schema'] == 7)
    require(type(bundle['occurrence_highwater']) is int and 0 <= bundle['occurrence_highwater'] < 2**63)
    require(type(bundle['tables']) is dict and set(bundle['tables']) == set(COLUMNS))
    total = 0
    for table, columns in COLUMNS.items():
        rows = bundle['tables'][table]
        require(type(rows) is list)
        total += len(rows)
        require(total <= MAX_ROWS)
        primary = sorted((pk, index + 1) for index, (_, _, _, _, pk) in enumerate(columns) if pk)
        seen, previous = set(), None
        for row in rows:
            require(type(row) is list and len(row) == len(columns) + 1)
            scalar(row[0], 'INTEGER', True)
            require(previous is None or row[0] > previous)
            previous = row[0]
            for value, (_, kind, required, _, pk) in zip(row[1:], columns):
                scalar(value, kind, required or bool(pk))
            key = tuple(row[index] for _, index in primary)
            require(key not in seen)
            seen.add(key)
        if table == 'operational_occurrences':
            require(bundle['occurrence_highwater'] >= max((row[1] for row in rows), default=0))
            # The explicit INTEGER PRIMARY KEY aliases SQLite's rowid.
            require(all(row[0] == row[1] for row in rows))
            keys = [(row[2], row[5]) for row in rows]
            require(len(keys) == len(set(keys)))
    for table, relations in FOREIGN_KEYS.items():
        for target, source_column, target_column in relations:
            source_index = next(i + 1 for i, c in enumerate(COLUMNS[table]) if c[0] == source_column)
            target_index = next(i + 1 for i, c in enumerate(COLUMNS[target]) if c[0] == target_column)
            targets = {row[target_index] for row in bundle['tables'][target]}
            require(all(row[source_index] in targets for row in bundle['tables'][table]))
    require(all(row[3] in ('pending', 'sent', 'failed') for row in bundle['tables']['deliveries']))
    require(all(row[3] in (1, 2) for row in bundle['tables']['event_identity_aliases']))
    mode = [row[2] for row in bundle['tables']['runtime_metadata'] if row[1] == 'database_mode']
    require(mode in (['production'], ['dry_run']))
    require(len(json.dumps(bundle, ensure_ascii=True, allow_nan=False).encode()) <= MAX_BYTES)
    return bundle


def authorize(action, first, second, database, trigger):
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ:
        if first == 'sqlite_master' and second in ('name', 'type'):
            return sqlite3.SQLITE_OK
        if first == 'sqlite_sequence' and second in ('name', 'seq'):
            return sqlite3.SQLITE_OK
        if first in COLUMNS and ((second or '').lower() == 'rowid' or second in {c[0] for c in COLUMNS[first]}):
            return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_PRAGMA and first == 'table_info' and second in COLUMNS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def configured_source(*, root=ROOT, environ=None):
    config, present = load_config(Path(root) / 'environment.json')
    env = os.environ if environ is None else environ
    section = config.get('alertad', {})
    require(isinstance(section, dict))
    path = env.get('SENTINEL_ALERTAD_SQLITE_PATH', section.get('sqlite_path'))
    require(type(path) is str and bool(path.strip()))
    return Path(path.strip())


def read_source(path, *, seconds=2):
    path = Path(path)
    require(local_file(path))
    for suffix in ('-wal', '-shm', '-journal'):
        local_file(Path(str(path) + suffix))
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=0.25)) as db:
        db.enable_load_extension(False)
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA trusted_schema=OFF')
        deadline = monotonic() + seconds
        db.set_progress_handler(lambda: monotonic() >= deadline, 1000)
        db.execute('BEGIN')
        require(db.execute('PRAGMA application_id').fetchone() == (0,))
        require(db.execute('PRAGMA user_version').fetchone() == (7,))
        db.set_authorizer(authorize)
        actual = db.execute("SELECT name,type FROM sqlite_master WHERE type IN ('table','view') LIMIT 257").fetchall()
        require(set(actual) == {(name, 'table') for name in COLUMNS} | {('sqlite_sequence', 'table')})
        rows, count, byte_count = {}, 0, 0
        for table, expected in COLUMNS.items():
            columns = tuple((row[1], row[2], bool(row[3]), row[4], row[5]) for row in
                            db.execute('PRAGMA table_info("' + table + '")'))
            require(columns == expected)
            # A single SQLite read transaction includes every table and the high-water mark.
            cursor = db.execute('SELECT rowid,* FROM "' + table + '" ORDER BY rowid LIMIT ?', (MAX_ROWS + 1,))
            records = []
            for row in cursor:
                count += 1
                require(count <= MAX_ROWS)
                require(all(value is None or type(value) in (int, str) for value in row))
                require(all(not isinstance(value, str) or len(value) <= MAX_CELL for value in row))
                record = list(row)
                byte_count += len(json.dumps(record, ensure_ascii=True, allow_nan=False).encode())
                require(byte_count <= MAX_BYTES)
                records.append(record)
            rows[table] = records
        sequence = db.execute('SELECT name,seq FROM sqlite_sequence LIMIT 2').fetchall()
        require(not sequence or len(sequence) == 1 and sequence[0][0] == 'operational_occurrences')
        result = validate({'schema': 7, 'tables': rows,
                           'occurrence_highwater': sequence[0][1] if sequence else 0})
        db.rollback()
        return result


def summary(bundle):
    validate(bundle)
    return {'tabelas': len(COLUMNS), 'campos_normalizados': sum(len(c) for c in COLUMNS.values()),
            'registros_por_tabela': {table: len(rows) for table, rows in bundle['tables'].items()},
            'entregas_por_estado': {state: sum(row[3] == state for row in bundle['tables']['deliveries'])
                                   for state in ('pending', 'sent', 'failed')},
            'ordem_identidades_textos_datas_e_tokens_preservados': True,
            'contador_de_ocorrencias_preservado': True,
            'contas_payloads_bookmarks_tokens_e_segredos_exportados': False}


def private_path(path):
    from scripts.database.migrate_regional_access import assert_private_acl
    path = Path(path)
    backup = Path(r'E:\Sentinel\PostgreSQL\backups')
    require(path.is_absolute() and path.name == 'alertad-v1.json' and path.parent.parent == backup and
            re.fullmatch(r'alertad-v1-rehearsal-[0-9]{8}_[0-9]{6}_[0-9]{3}', path.parent.name))
    for parent in (backup.parent.parent, backup.parent, backup, path.parent):
        info = parent.lstat()
        require(parent.is_dir() and not parent.is_symlink() and not getattr(info, 'st_file_attributes', 0) & 0x400)
    if path.exists():
        require(local_file(path))
    assert_private_acl(path.parent, path)


def read_bundle(path):
    require(local_file(path) and Path(path).stat().st_size <= MAX_BYTES)
    with Path(path).open('rb') as stream:
        raw = stream.read(MAX_BYTES + 1)
    require(len(raw) <= MAX_BYTES)
    def unique(items):
        result = {}
        for key, value in items:
            require(key not in result)
            result[key] = value
        return result
    return validate(json.loads(raw.decode('utf-8'), object_pairs_hook=unique))


def freeze(path):
    original = read_source(configured_source())
    raw = json.dumps(original, ensure_ascii=True, allow_nan=False).encode()
    with Path(path).open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    require(read_bundle(path) == original)
    return {**summary(original), 'modo': 'copia_congelada_alertad_v1',
            'snapshot_atomico_no_banco_v1': True, 'copia_integral_relegida_confere': True,
            'fonte_modificada': False, 'backend_alterado': False, 'workers_alterados': False}


def model_empty(cursor):
    for table in ('state',) + tuple(COLUMNS):
        cursor.execute('SELECT count(*) FROM operacional.alertad_v1_' + table)
        require(cursor.fetchone() == (0,))


def exercise(cursor, bundle):
    validate(bundle)
    model_empty(cursor)
    for table in TABLE_ORDER:
        names = ['source_order'] + [column[0] for column in COLUMNS[table]]
        fields = ','.join('"' + name + '"' for name in names)
        sql = ('INSERT INTO operacional.alertad_v1_' + table + ' (' + fields + ') VALUES (' +
               ','.join('%s' for _ in names) + ') RETURNING ' + fields)
        for row in bundle['tables'][table]:
            cursor.execute(sql, row)
            require(cursor.fetchone() == tuple(row))
        cursor.execute('SELECT ' + fields + ' FROM operacional.alertad_v1_' + table + ' ORDER BY source_order')
        require(cursor.fetchall() == [tuple(row) for row in bundle['tables'][table]])
    cursor.execute('INSERT INTO operacional.alertad_v1_state VALUES (1,7,%s) RETURNING source_schema,occurrence_highwater',
                   (bundle['occurrence_highwater'],))
    require(cursor.fetchone() == (7, bundle['occurrence_highwater']))


def rehearse(database, path):
    require(type(database) is str and DATABASE.fullmatch(database) is not None)
    original = read_bundle(path)
    from scripts.database.postgresql_backup import runtime_guard
    from services.operational_postgres_credentials import read_collector_password
    import psycopg
    runtime_guard()
    # Deliberately avoid psycopg's normal-exit context manager, which commits.
    db = psycopg.connect(host='127.0.0.1', port=5433, dbname=database, user='sentinel_collector',
                         password=read_collector_password(), connect_timeout=5, autocommit=False,
                         options='-c search_path=pg_catalog -c timezone=UTC')
    try:
        with db.cursor() as cursor:
            cursor.execute('SELECT current_database(),current_user,inet_server_port()')
            require(cursor.fetchone() == (database, 'sentinel_collector', 5433))
            cursor.execute("SET LOCAL lock_timeout='2s'")
            cursor.execute("SET LOCAL statement_timeout='15s'")
            exercise(cursor, original)
            require(read_bundle(path) == original)
        db.rollback()
        with db.cursor() as cursor:
            model_empty(cursor)
        db.rollback()
    finally:
        try:
            db.rollback()
        finally:
            db.close()
    return {**summary(original), 'modo': 'ensaio_modelo_alertad_v1_sql_revertido',
            'postgresql_acessado': True, 'credencial_sql_existente_utilizada': True,
            'banco_isolado': database, 'returning_e_select_integrais_conferidos': True,
            'rollback_confirmado': True, 'tabelas_isoladas_vazias_confirmadas': True,
            'commit_dados_executado': False, 'schema_somente_no_isolado': True,
            'backend_alterado': False, 'workers_alterados': False, 'alertas_enviados': False,
            'v2_acessado': False, 'cofre_das_ferramentas_acessado': False,
            'runtime_v1_sql_ainda_nao_implementado': True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--freeze-to', type=Path)
    mode.add_argument('--rehearse-db')
    parser.add_argument('--source', type=Path)
    args = parser.parse_args(argv)
    stage = 'contexto'
    try:
        from scripts.database.postgresql_backup import runtime_guard
        runtime_guard()
        if args.freeze_to:
            require(args.source is None)
            stage = 'copia_restrita'
            private_path(args.freeze_to)
            result = freeze(args.freeze_to)
        else:
            require(args.source is not None)
            stage = 'modelo_sql_isolado'
            private_path(args.source)
            result = rehearse(args.rehearse_db, args.source)
    except Exception:
        print(json.dumps({'modo': 'ensaio_alertad_v1_nao_confirmado', 'etapa': stage,
                          'backend_alterado': False, 'workers_alterados': False,
                          'orientacao': 'Preserve a copia e o isolado; envie somente este retorno.'}))
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=True, allow_nan=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
