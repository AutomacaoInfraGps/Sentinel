"""Freeze native firmware inventory and rehearse in a rollback-only isolated database."""
import argparse
from contextlib import contextmanager
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import sqlite3

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts.database import audit_switch_firmware_inventory_source as source
from scripts.database.audit_vpn_observation_source import read
from scripts.database.audit_ap_sources import _unique_object
from services import switch_firmware_inventory_repository as repository

REHEARSAL_NAME = re.compile(r'sentinel_switch_firmware_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}')


def require_idle_updates(path):
    """Before stopping the web, inspect only running status, never job secrets."""
    path = Path(path)
    if not path.is_file():
        raise repository.FirmwareInventoryError('conflito')
    def authorize(action, first, second, database, trigger):
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ and first == 'scheduled_updates' and second == 'status':
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro&cache=private',
                                uri=True, timeout=2)) as connection:
        connection.execute('PRAGMA query_only=ON')
        connection.set_authorizer(authorize)
        row = connection.execute("SELECT status FROM scheduled_updates WHERE status='running' LIMIT 1").fetchone()
        if row is not None:
            raise repository.FirmwareInventoryError('conflito')


def read_bundle(path):
    def invalid(value):
        raise ValueError()
    return repository.validate_inventory(json.loads(read(path).decode('utf-8-sig'),
        object_pairs_hook=_unique_object, parse_constant=invalid))


def freeze(destination):
    records, status = source.read_inventory(source.DATABASE_PATH)
    payload = repository.validate_inventory(records)
    report = source.summarize(payload)
    again, _ = source.read_inventory(source.DATABASE_PATH)
    if source.summarize(repository.validate_inventory(again))['digest_carga'] != report['digest_carga']:
        raise ValueError()
    with destination.open('xb') as stream:
        stream.write(json.dumps(payload, ensure_ascii=True, allow_nan=False).encode())
        stream.flush()
        os.fsync(stream.fileno())
    if read_bundle(destination) != payload:
        raise ValueError()
    return {**report, 'modo': 'copia_congelada_inventario_firmware',
            'copia_criada': True, 'arquivo_origem_modificado': False,
            'arquivos_logicos_modificados': True}


def rehearsal_repository(database, *, connection_factory=None):
    if not isinstance(database, str) or not REHEARSAL_NAME.fullmatch(database):
        raise repository.FirmwareInventoryError('dados_invalidos')

    def identity(cursor):
        cursor.execute('SELECT current_database(),current_user,inet_server_port()')
        if cursor.fetchone() != (database, 'sentinel_collector', 5433):
            raise repository.FirmwareInventoryError()

    def connect(*, read_only=False):
        import psycopg
        from core.secret_store import JsonSecretStore
        from services.operational_postgres import SECRET_REFERENCE
        secret = JsonSecretStore().get(SECRET_REFERENCE)
        try:
            return psycopg.connect(host='127.0.0.1', port=5433, dbname=database,
                user='sentinel_collector', password=secret, connect_timeout=3,
                application_name='sentinel_switch_firmware_rehearsal', options='-c search_path=pg_catalog')
        finally:
            secret = None

    @contextmanager
    def rollback_connection(*, read_only=False):
        connection = (connection_factory or connect)(read_only=read_only)
        try:
            if connection.autocommit is not False:
                raise repository.FirmwareInventoryError('conflito')
            yield connection
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()

    return repository.FirmwareInventoryRepository(connection_factory=rollback_connection, identity_validator=identity)


def require_empty(repo):
    try:
        repo.read()
    except repository.FirmwareInventoryError as error:
        if error.code == 'nao_inicializado':
            return
        raise
    raise repository.FirmwareInventoryError('conflito')


def fingerprint(repo):
    state = []
    with repo._cursor() as cursor:
        for table in ('fontes_firmware_switches', 'inventario_firmware_switches',
                      'sincronizacoes_firmware_switches'):
            cursor.execute('SELECT * FROM operacional.' + table)
            state.append(sorted(json.dumps(row, ensure_ascii=True, default=str) for row in cursor.fetchall()))
    return hashlib.sha256(json.dumps(state, ensure_ascii=True).encode()).digest()


def verify_live(path, payload):
    expected = source.summarize(payload)['digest_carga']
    current, _ = source.read_inventory(source.DATABASE_PATH)
    if (source.summarize(read_bundle(path))['digest_carga'] != expected
            or source.summarize(repository.validate_inventory(current))['digest_carga'] != expected):
        raise repository.FirmwareInventoryError('conflito')
    return True


def inspect_database(repo, *, expected=None):
    try:
        snapshot = repo.read()
    except repository.FirmwareInventoryError as error:
        if error.code != 'nao_inicializado' or expected is not None:
            raise
        return {'autoridade_inicializada': False, 'destino_vazio': True, 'sqlite_lido': False}
    report = source.summarize(snapshot.payload)
    if expected is not None and report['digest_carga'] != source.summarize(expected)['digest_carga']:
        raise repository.FirmwareInventoryError('conflito')
    report.pop('cofre_acessado', None)
    return {**report, 'modo': 'conferencia_sql_somente_leitura', 'postgresql_acessado': True,
        'revisao': snapshot.revision, 'autoridade_inicializada': True, 'relatorio_sql_validado': True,
        'sqlite_lido': False, 'copia_congelada_lida': expected is not None,
        'conteudo_integral_confere_com_origem': True if expected is not None else None}


def rehearse(repo, path, expected_digest):
    payload = read_bundle(path)
    report = source.summarize(payload)
    if report['digest_carga'] != expected_digest:
        raise repository.FirmwareInventoryError('conflito')
    require_empty(repo)
    before = fingerprint(repo)
    saved = repo.initialize(payload, verify_source=lambda: read_bundle(path) == payload)
    if saved.revision != 1 or saved.payload != payload:
        raise repository.FirmwareInventoryError('conflito')
    require_empty(repo)
    if fingerprint(repo) != before:
        raise repository.FirmwareInventoryError('conflito')
    report.pop('cofre_acessado', None)
    return {**report, 'modo': 'ensaio_sql_revertido', 'postgresql_acessado': True,
        'credencial_sql_existente_utilizada': True, 'revisao': 1,
        'rollback_confirmado': True, 'commit_executado': False,
        'espelho_anterior_preservado': True, 'espelho_gravado_nesta_etapa': False,
        'backend_alterado': False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--freeze-to', type=Path)
    modes.add_argument('--rehearse-db')
    modes.add_argument('--check-database', action='store_true')
    modes.add_argument('--check-source', action='store_true')
    modes.add_argument('--apply', action='store_true')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--expected-digest')
    parser.add_argument('--verify-source', action='store_true')
    parser.add_argument('--writers-stopped', action='store_true')
    parser.add_argument('--runtime-account-confirmed', action='store_true')
    args = parser.parse_args(argv)
    stage = 'validacao_contexto'
    commit_possible = False
    try:
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise ValueError()
        if args.verify_source and not args.check_database:
            raise ValueError()
        if (args.writers_stopped or args.runtime_account_confirmed) and not args.apply:
            raise ValueError()
        if args.freeze_to is not None:
            if args.source is not None or args.expected_digest is not None:
                raise ValueError()
            stage = 'copia_restrita_inventario_firmware'
            report = freeze(args.freeze_to)
        elif args.rehearse_db is not None:
            if (args.source is None or not isinstance(args.expected_digest, str)
                    or not re.fullmatch('[0-9a-f]{64}', args.expected_digest)):
                raise ValueError()
            repo = rehearsal_repository(args.rehearse_db)
            stage = 'ensaio_sql_isolado'
            report = rehearse(repo, args.source, args.expected_digest)
        elif args.check_database:
            if args.source is not None and not args.verify_source:
                raise ValueError()
            expected = read_bundle(args.source) if args.verify_source and args.source is not None else None
            if args.verify_source and expected is None:
                raise ValueError()
            stage = 'conferencia_sql'
            report = inspect_database(repository.FirmwareInventoryRepository(), expected=expected)
        else:
            if args.source is None:
                raise ValueError()
            stage = 'leitura_inventario_congelado'
            payload = read_bundle(args.source)
            report = source.summarize(payload)
            if args.check_source:
                verify_live(args.source, payload)
                report.update(inventario_atual_confere=True)
            if args.apply:
                from services import switch_firmware_inventory_storage as storage
                stage = 'validacao_confirmacoes'
                if (args.expected_digest != report['digest_carga'] or not args.writers_stopped
                        or not args.runtime_account_confirmed or storage.enabled()):
                    raise repository.FirmwareInventoryError('conflito')
                stage = 'verificacao_web_parada'
                from scripts.database.migrate_vm_runtime import require_stopped_web
                require_stopped_web()
                def verify():
                    if storage.enabled():
                        raise repository.FirmwareInventoryError('conflito')
                    return verify_live(args.source, payload)
                verify()
                stage = 'inicializacao_sql'
                commit_possible = True
                saved = repository.FirmwareInventoryRepository().initialize(payload, verify_source=verify)
                if saved.revision != 1 or saved.payload != payload:
                    raise repository.FirmwareInventoryError('conflito')
                report.pop('cofre_acessado', None)
                report.update(modo='carga_sql_confirmada', postgresql_acessado=True, revisao=1,
                    commit_executado=True, rollback_confirmado=False, credencial_sql_existente_utilizada=True)
    except Exception as error:
        print(json.dumps({'modo': 'operacao_nao_confirmada', 'etapa': stage,
                          'backend_alterado': False, 'commit_executado': False,
                          'codigo': error.code if isinstance(error, repository.FirmwareInventoryError) else 'indisponivel',
                          'resultado_de_commit_incerto_possivel': commit_possible,
                          'dados_sensiveis_exportados': False}))
        return 1
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
