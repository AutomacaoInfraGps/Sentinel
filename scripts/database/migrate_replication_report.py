"""Controlled dual-source migration; default is simulation, never backend selection."""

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


def freeze_sources(directory):
    directory = Path(directory)
    if not directory.is_absolute() or not directory.is_dir() or storage.enabled():
        raise repository.ReplicationReportError('conflito')
    paths = storage.source_paths()
    if paths['local'] == paths['publica']:
        raise repository.ReplicationReportError('conflito')
    raw = {}
    for key, path in paths.items():
        try:
            raw[key] = path.read_bytes()
        except FileNotFoundError:
            raw[key] = None
    payload = build_payload(raw['local'], raw['publica'])
    bundle = _raw(payload)
    snapshot = build_snapshot(bundle)
    sources = {}
    for key, value in raw.items():
        sources[key] = {'path': str(paths[key]), 'sha256': hashlib.sha256(value).hexdigest() if value is not None else None}
        if value is not None:
            with (directory / (key + '-original.json')).open('xb') as stream:
                stream.write(value)
    manifest = {'version': 1, 'digest': snapshot.digest, 'sources': sources}
    with (directory / 'bundle.json').open('xb') as stream:
        stream.write(bundle)
    with (directory / 'origens.json').open('xb') as stream:
        stream.write(_raw(manifest))
    verify_frozen_sources(directory)
    return snapshot.summary


def verify_frozen_sources(directory, *, allow_retired=False):
    directory = Path(directory)
    manifest = json.loads((directory / 'origens.json').read_bytes().decode('utf-8-sig'), object_pairs_hook=storage._unique)
    snapshot = build_snapshot((directory / 'bundle.json').read_bytes())
    paths = storage.source_paths()
    if (not isinstance(manifest, dict) or set(manifest) != {'version', 'digest', 'sources'}
            or type(manifest['version']) is not int or manifest['version'] != 1
            or manifest['digest'] != snapshot.digest or not isinstance(manifest['sources'], dict)
            or set(manifest['sources']) != {'local', 'publica'}
            or paths['local'] == paths['publica']):
        raise repository.ReplicationReportError('conflito')
    originals = {}
    for key, path in paths.items():
        item = manifest['sources'][key]
        if (not isinstance(item, dict) or set(item) != {'path', 'sha256'} or item['path'] != str(path)):
            raise repository.ReplicationReportError('conflito')
        digest = item['sha256']
        retired = directory / (key + '-retirado.json')
        if digest is None:
            if path.exists() or retired.exists() or snapshot.payload[key] is not None:
                raise repository.ReplicationReportError('conflito')
            originals[key] = None
            continue
        if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
            raise repository.ReplicationReportError('conflito')
        originals[key] = (directory / (key + '-original.json')).read_bytes()
        if hashlib.sha256(originals[key]).hexdigest() != digest:
            raise repository.ReplicationReportError('conflito')
        current = path.read_bytes() if path.exists() else retired.read_bytes() if allow_retired else None
        if current is None or hashlib.sha256(current).hexdigest() != digest or (path.exists() and retired.exists()):
            raise repository.ReplicationReportError('conflito')
    if build_payload(originals['local'], originals['publica']) != snapshot.payload:
        raise repository.ReplicationReportError('conflito')
    return snapshot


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
    modes.add_argument('--apply', action='store_true')
    parser.add_argument('--source', type=Path, help='Copia congelada contendo local e publica; nao e um JSON individual.')
    parser.add_argument('--verify-source', action='store_true')
    parser.add_argument('--expected-digest')
    parser.add_argument('--frozen-directory', type=Path)
    parser.add_argument('--writers-stopped', action='store_true')
    parser.add_argument('--runtime-account-confirmed', action='store_true')
    args = parser.parse_args(argv)
    stage, commit_possible = 'validacao_contexto', False
    try:
        if (args.apply or args.check_database or args.rehearse_db is not None) and not allowed_runtime():
            raise repository.ReplicationReportError()
        if args.verify_source and not args.check_database:
            raise repository.ReplicationReportError('dados_invalidos')
        if args.rehearse_db is not None and (not REHEARSAL_NAME.fullmatch(args.rehearse_db) or args.source is None):
            raise repository.ReplicationReportError('dados_invalidos')
        if args.apply:
            if (args.frozen_directory is None or args.source is not None or not args.writers_stopped
                    or not args.runtime_account_confirmed or storage.enabled()):
                raise repository.ReplicationReportError('conflito')
            stage = 'verificacao_web_parada'
            from scripts.database.migrate_vm_runtime import require_stopped_web
            require_stopped_web()
            stage = 'origens_congeladas'
            snapshot = verify_frozen_sources(args.frozen_directory)
            if snapshot.digest != args.expected_digest:
                raise repository.ReplicationReportError('conflito')
            def verify_apply():
                if storage.enabled() or verify_frozen_sources(args.frozen_directory) != snapshot:
                    raise repository.ReplicationReportError('conflito')
            stage = 'inicializacao_sql'
            commit_possible = True
            result = repository.ReplicationReportRepository().initialize(snapshot.payload, verify_source=verify_apply)
            if result.revision != 1 or result.payload != snapshot.payload:
                raise repository.ReplicationReportError('conflito')
            report = {**snapshot.summary, 'modo': 'carga_sql_confirmada', 'postgresql_acessado': True,
                      'commit_executado': True, 'revisao': 1, 'origens_verificadas_sem_alteracao': True}
            report.pop('cofre_acessado', None)
        elif args.check_database and not args.verify_source:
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
                          'resultado_de_commit_incerto_possivel': commit_possible,
                          'backend_alterado': False}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
