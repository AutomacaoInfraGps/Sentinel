"""Dual-source replication simulation/check/rehearsal; production apply is not exposed."""

import argparse
from dataclasses import dataclass
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.audit_replication_report_source import build_payload, simulate
from services import replication_report_repository as repository
from services import replication_report_storage as storage

REHEARSAL_NAME = re.compile(r'sentinel_replication_report_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}')


@dataclass(frozen=True, repr=False)
class Snapshot:
    payload: dict
    source_hash: bytes
    summary: dict

    @property
    def digest(self):
        return self.summary['digest_carga']


def _raw(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':')).encode()


def build_snapshot(raw):
    if not isinstance(raw, bytes) or not raw or len(raw) > 8_000_000:
        raise repository.ReplicationReportError('dados_invalidos')
    try:
        payload = repository.validate_report(json.loads(raw.decode('utf-8-sig'), object_pairs_hook=storage._unique))
    except (ValueError, UnicodeError, RecursionError):
        raise repository.ReplicationReportError('dados_invalidos') from None
    report = simulate(*(_raw(payload[key]) if payload[key] is not None else None for key in ('local', 'publica')))
    return Snapshot(payload, hashlib.sha256(raw).digest(), report)


def capture_live():
    paths = storage.source_paths()
    def read(path):
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None
    raw = {key: read(path) for key, path in paths.items()}
    payload = build_payload(raw['local'], raw['publica'])
    if storage.source_paths() != paths or any(read(paths[key]) != value for key, value in raw.items()):
        raise repository.ReplicationReportError('conflito')
    return _raw(payload)


def allowed_runtime():
    return (os.environ.get('COMPUTERNAME', '').upper() == 'RIGEL'
            and os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() == 'production')


def rehearsal_repository(database, *, connection_factory=None):
    if not isinstance(database, str) or not REHEARSAL_NAME.fullmatch(database):
        raise repository.ReplicationReportError('dados_invalidos')

    def identity(cursor):
        cursor.execute('SELECT current_database(),current_user,inet_server_port()')
        if cursor.fetchone() != (database, 'sentinel_collector', 5433):
            raise repository.ReplicationReportError()

    def connect(*, read_only=False):
        import psycopg
        from core.secret_store import JsonSecretStore
        from services.operational_postgres import SECRET_REFERENCE
        secret = JsonSecretStore().get(SECRET_REFERENCE)
        try:
            return psycopg.connect(host='127.0.0.1', port=5433, dbname=database,
                user='sentinel_collector', password=secret, connect_timeout=3,
                application_name='sentinel_replication_report_rehearsal', options='-c search_path=pg_catalog')
        finally:
            secret = None

    @contextmanager
    def rollback_connection(*, read_only=False):
        connection = (connection_factory or connect)(read_only=read_only)
        try:
            if connection.autocommit is not False:
                raise repository.ReplicationReportError('conflito')
            yield connection
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()

    return repository.ReplicationReportRepository(connection_factory=rollback_connection, identity_validator=identity)


def inspect_database(repo, *, expected=None):
    try:
        snapshot = repo.read()
    except repository.ReplicationReportError as error:
        if error.code != 'nao_inicializado' or expected is not None:
            raise
        return {'autoridade_inicializada': False, 'destino_vazio': True, 'cadastro_json_lido': False}
    if expected is not None and snapshot.payload != expected.payload:
        raise repository.ReplicationReportError('conflito')
    report = build_snapshot(_raw(snapshot.payload)).summary
    for key in ('modo', 'postgresql_acessado', 'cofre_acessado'):
        report.pop(key)
    return {**report, 'revisao': snapshot.revision, 'autoridade_inicializada': True,
            'relatorio_sql_validado': True, 'cadastro_json_lido': expected is not None,
            'conteudo_integral_confere_com_origem': True if expected is not None else None}


def _legacy_fingerprint(repo):
    from scripts.database.import_replication_catalog import TABLES
    state = []
    with repo._cursor() as cursor:
        for table in (*TABLES, 'sincronizacoes_replicacao_ad'):
            cursor.execute('SELECT * FROM operacional.' + table)
            state.append(sorted(json.dumps(row, ensure_ascii=True, default=str) for row in cursor.fetchall()))
    return hashlib.sha256(_raw(state)).digest()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--check-database', action='store_true')
    modes.add_argument('--rehearse-db')
    parser.add_argument('--source', type=Path, help='Copia congelada contendo local e publica; nao e um JSON individual.')
    parser.add_argument('--verify-source', action='store_true')
    parser.add_argument('--expected-digest')
    args = parser.parse_args(argv)
    stage = 'validacao_contexto'
    try:
        if (args.check_database or args.rehearse_db is not None) and not allowed_runtime():
            raise repository.ReplicationReportError()
        if args.verify_source and not args.check_database:
            raise repository.ReplicationReportError('dados_invalidos')
        if args.rehearse_db is not None and (not REHEARSAL_NAME.fullmatch(args.rehearse_db) or args.source is None):
            raise repository.ReplicationReportError('dados_invalidos')
        if args.check_database and not args.verify_source:
            stage = 'conferencia_sql'
            report = {'modo': 'conferencia_sql_somente_leitura', 'postgresql_acessado': True,
                      **inspect_database(repository.ReplicationReportRepository())}
        else:
            if not args.check_database and storage.enabled():
                raise repository.ReplicationReportError('conflito')
            stage = 'leitura_origem'
            raw = args.source.read_bytes() if args.source is not None else capture_live()
            snapshot = build_snapshot(raw)
            def verify():
                if storage.enabled():
                    raise repository.ReplicationReportError('conflito')
                current = args.source.read_bytes() if args.source is not None else capture_live()
                if hashlib.sha256(current).digest() != snapshot.source_hash:
                    raise repository.ReplicationReportError('conflito')
            report = dict(snapshot.summary)
            if args.check_database:
                stage = 'conferencia_sql'
                report = {'modo': 'conferencia_sql_somente_leitura', 'postgresql_acessado': True,
                          **inspect_database(repository.ReplicationReportRepository(), expected=snapshot)}
            else:
                verify()
                if args.rehearse_db is not None:
                    if args.expected_digest != snapshot.digest:
                        raise repository.ReplicationReportError('conflito')
                    stage = 'destino_isolado'
                    repo = rehearsal_repository(args.rehearse_db)
                    if inspect_database(repo)['autoridade_inicializada']:
                        raise repository.ReplicationReportError('conflito')
                    before = _legacy_fingerprint(repo)
                    stage = 'inicializacao_revertida'
                    result = repo.initialize(snapshot.payload, verify_source=verify)
                    if result.revision != 1 or result.payload != snapshot.payload:
                        raise repository.ReplicationReportError('conflito')
                    stage = 'conferencia_rollback'
                    if inspect_database(repo)['autoridade_inicializada'] or _legacy_fingerprint(repo) != before:
                        raise repository.ReplicationReportError('conflito')
                    report.pop('cofre_acessado', None)
                    report.update(modo='ensaio_sql_revertido', postgresql_acessado=True, revisao=1,
                                  commit_executado=False, rollback_confirmado=True, espelho_legado_preservado=True)
        print(json.dumps(report, indent=2, ensure_ascii=True))
        return 0
    except Exception as error:
        print(json.dumps({'modo': 'operacao_nao_confirmada', 'etapa': stage,
                          'codigo': error.code if isinstance(error, repository.ReplicationReportError) else 'indisponivel',
                          'commit_executado': False, 'backend_alterado': False}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
