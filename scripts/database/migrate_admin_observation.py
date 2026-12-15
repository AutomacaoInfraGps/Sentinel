"""Controlled observed-admin state load; default is simulation, never activation."""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.audit_admin_observation_source import simulate, _unique_object, _read
from services import admin_observation_repository as repository
from services import admin_observation_storage as storage

REHEARSAL_NAME = re.compile(r'sentinel_admin_observation_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}')


@dataclass(frozen=True, repr=False)
class Snapshot:
    payload: object
    source_hash: bytes
    summary: dict

    @property
    def digest(self):
        return self.summary['digest_carga']


def build_snapshot(raw, *, allow_empty=False):
    report = simulate(raw, allow_empty=allow_empty)
    payload = repository.validate_report(json.loads(
        raw.decode('utf-8-sig'), object_pairs_hook=_unique_object))
    return Snapshot(payload, hashlib.sha256(raw).digest(), report)


def verify_current(path, snapshot):
    if hashlib.sha256(_read(path)).digest() != snapshot.source_hash:
        raise repository.AdminObservationError('conflito')


def allowed_runtime():
    return (os.environ.get('COMPUTERNAME', '').upper() == 'RIGEL'
            and os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() == 'production')


def rehearsal_repository(database, *, connection_factory=None):
    if not isinstance(database, str) or not REHEARSAL_NAME.fullmatch(database):
        raise repository.AdminObservationError('dados_invalidos')

    def identity(cursor):
        cursor.execute('SELECT current_database(),current_user,inet_server_port()')
        if cursor.fetchone() != (database, 'sentinel_collector', 5433):
            raise repository.AdminObservationError()

    def connect(*, read_only=False):
        import psycopg
        from core.secret_store import JsonSecretStore
        from services.operational_postgres import SECRET_REFERENCE
        secret = JsonSecretStore().get(SECRET_REFERENCE)
        try:
            return psycopg.connect(host='127.0.0.1', port=5433, dbname=database,
                user='sentinel_collector', password=secret, connect_timeout=3,
                application_name='sentinel_admin_observation_rehearsal', options='-c search_path=pg_catalog')
        finally:
            secret = None

    @contextmanager
    def rollback_connection(*, read_only=False):
        connection = (connection_factory or connect)(read_only=read_only)
        try:
            if connection.autocommit is not False:
                raise repository.AdminObservationError('conflito')
            yield connection
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()

    return repository.AdminObservationRepository(connection_factory=rollback_connection, identity_validator=identity)


def inspect_database(repo, *, expected=None):
    try:
        snapshot = repo.read()
    except repository.AdminObservationError as error:
        if error.code != 'nao_inicializado' or expected is not None:
            raise
        return {'autoridade_inicializada': False, 'destino_vazio': True, 'cadastro_json_lido': False}
    if expected is not None and snapshot.payload != expected.payload:
        raise repository.AdminObservationError('conflito')
    report = simulate(json.dumps(snapshot.payload, ensure_ascii=True).encode(), allow_empty=True)
    for key in ('modo', 'postgresql_acessado', 'cofre_acessado'):
        report.pop(key)
    return {**report, 'revisao': snapshot.revision, 'autoridade_inicializada': True,
            'relatorio_sql_validado': True, 'cadastro_json_lido': expected is not None,
            'conteudo_integral_confere_com_origem': True if expected is not None else None}


def _legacy_fingerprint(repo):
    # Compare the untouched legacy mirror privately, without exporting its contents.
    from scripts.database.import_admin_catalog import TABLES
    tables = (*TABLES, 'sincronizacoes_monitor_admins', 'admin_baseline_runtime')
    state = []
    with repo._cursor() as cursor:
        for table in tables:
            cursor.execute('SELECT * FROM operacional.' + table)
            rows = sorted(json.dumps(row, ensure_ascii=True, default=str) for row in cursor.fetchall())
            state.append(rows)
    return hashlib.sha256(json.dumps(state, ensure_ascii=True).encode()).digest()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--check-database', action='store_true')
    modes.add_argument('--rehearse-db', metavar='BANCO_ISOLADO')
    modes.add_argument('--apply', action='store_true')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--allow-empty', action='store_true')
    parser.add_argument('--verify-source', action='store_true')
    parser.add_argument('--expected-digest')
    parser.add_argument('--writers-stopped', action='store_true')
    parser.add_argument('--runtime-account-confirmed', action='store_true')
    args = parser.parse_args(argv)
    stage, commit_possible = 'validacao_contexto', False
    try:
        sql = args.apply or args.check_database or args.rehearse_db is not None
        if sql and not allowed_runtime():
            raise repository.AdminObservationError()
        if args.verify_source and not args.check_database:
            raise repository.AdminObservationError('dados_invalidos')
        if args.rehearse_db is not None and not REHEARSAL_NAME.fullmatch(args.rehearse_db):
            raise repository.AdminObservationError('dados_invalidos')
        if args.check_database:
            expected = None
            if args.verify_source:
                stage = 'leitura_origem'
                path = args.source if args.source is not None else storage.SOURCE_PATH
                expected = build_snapshot(path.read_bytes(), allow_empty=args.allow_empty)
            stage = 'conferencia_sql'
            report = {'modo': 'conferencia_sql_somente_leitura', 'postgresql_acessado': True,
                      **inspect_database(repository.AdminObservationRepository(), expected=expected)}
        else:
            stage = 'configuracao_backend'
            if storage.enabled():
                raise repository.AdminObservationError('conflito')
            stage = 'leitura_origem'
            path = args.source if args.source is not None else storage.SOURCE_PATH
            snapshot = build_snapshot(path.read_bytes(), allow_empty=args.allow_empty)
            report = dict(snapshot.summary)
            if args.apply or args.rehearse_db is not None:
                stage = 'validacao_confirmacoes'
                if args.expected_digest != snapshot.digest:
                    raise repository.AdminObservationError('conflito')
                if args.apply:
                    storage._canonical(path)
                    if not args.writers_stopped or not args.runtime_account_confirmed:
                        raise repository.AdminObservationError('conflito')
                    stage = 'verificacao_web_parada'
                    from scripts.database.migrate_vm_runtime import require_stopped_web
                    require_stopped_web()
                def verify():
                    if storage.enabled():
                        raise repository.AdminObservationError('conflito')
                    if args.apply:
                        storage._canonical(path)
                    verify_current(path, snapshot)
                verify()
                repo = (rehearsal_repository(args.rehearse_db) if args.rehearse_db is not None
                        else repository.AdminObservationRepository())
                if args.rehearse_db is not None:
                    stage = 'conferencia_destino_isolado'
                    if inspect_database(repo)['autoridade_inicializada']:
                        raise repository.AdminObservationError('conflito')
                    before = _legacy_fingerprint(repo)
                stage = 'inicializacao_sql'
                commit_possible = args.apply
                result = repo.initialize(snapshot.payload, verify_source=verify)
                if result.revision != 1 or result.payload != snapshot.payload:
                    raise repository.AdminObservationError('conflito')
                if args.rehearse_db is not None:
                    stage = 'conferencia_rollback'
                    if (inspect_database(repo)['autoridade_inicializada']
                            or _legacy_fingerprint(repo) != before):
                        raise repository.AdminObservationError('conflito')
                report.pop('cofre_acessado', None)
                report.update(modo='carga_sql_confirmada' if args.apply else 'ensaio_sql_revertido',
                              postgresql_acessado=True, revisao=1, commit_executado=args.apply,
                              rollback_confirmado=not args.apply,
                              espelho_legado_preservado=True if not args.apply else None,
                              baseline_acessada=not args.apply,
                              baseline_modificada=False,
                              espelho_legado_alterado_pelo_script=False)
    except Exception as error:
        print(json.dumps({'modo': 'operacao_nao_confirmada', 'etapa': stage,
            'codigo': error.code if isinstance(error, repository.AdminObservationError) else 'indisponivel',
            'resultado_de_commit_incerto_possivel': commit_possible,
            'orientacao': 'Nao repetir carga sem conferencia. Nenhum backend foi ativado.'}))
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
