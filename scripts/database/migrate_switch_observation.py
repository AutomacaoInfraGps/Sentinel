"""Switch observation simulation and rollback-only rehearsal; no production load."""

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

from scripts.database.audit_switch_observation_source import SOURCE_PATH, load, simulate, _read
from services import switch_observation_repository as repository

REHEARSAL_NAME = re.compile(r'sentinel_switch_observation_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}')


@dataclass(frozen=True, repr=False)
class Snapshot:
    payload: dict
    source_hash: bytes
    summary: dict

    @property
    def digest(self):
        return self.summary['digest_carga']


def build_snapshot(raw, *, allow_empty=False):
    report = simulate(raw, allow_empty=allow_empty)
    return Snapshot(repository.validate_report(load(raw)), hashlib.sha256(raw).digest(), report)


def verify_current(path, snapshot):
    if hashlib.sha256(_read(path)).digest() != snapshot.source_hash:
        raise repository.SwitchObservationError('conflito')


def allowed_runtime():
    return (os.environ.get('COMPUTERNAME', '').upper() == 'RIGEL'
            and os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() == 'production')


def rehearsal_repository(database, *, connection_factory=None):
    if not isinstance(database, str) or not REHEARSAL_NAME.fullmatch(database):
        raise repository.SwitchObservationError('dados_invalidos')

    def identity(cursor):
        cursor.execute('SELECT current_database(),current_user,inet_server_port()')
        if cursor.fetchone() != (database, 'sentinel_collector', 5433):
            raise repository.SwitchObservationError()

    def connect(*, read_only=False):
        import psycopg
        from core.secret_store import JsonSecretStore
        from services.operational_postgres import SECRET_REFERENCE
        secret = JsonSecretStore().get(SECRET_REFERENCE)
        try:
            return psycopg.connect(host='127.0.0.1', port=5433, dbname=database,
                user='sentinel_collector', password=secret, connect_timeout=3,
                application_name='sentinel_switch_observation_rehearsal', options='-c search_path=pg_catalog')
        finally:
            secret = None

    @contextmanager
    def rollback_connection(*, read_only=False):
        connection = (connection_factory or connect)(read_only=read_only)
        try:
            if connection.autocommit is not False:
                raise repository.SwitchObservationError('conflito')
            yield connection
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()

    return repository.SwitchObservationRepository(connection_factory=rollback_connection, identity_validator=identity)


def inspect_database(repo, *, expected=None):
    try:
        snapshot = repo.read()
    except repository.SwitchObservationError as error:
        if error.code != 'nao_inicializado' or expected is not None:
            raise
        return {'autoridade_inicializada': False, 'destino_vazio': True, 'cadastro_json_lido': False}
    if expected is not None and snapshot.payload != expected.payload:
        raise repository.SwitchObservationError('conflito')
    report = simulate(json.dumps(snapshot.payload, ensure_ascii=True).encode(), allow_empty=True)
    for key in ('modo', 'postgresql_acessado', 'cofre_acessado'):
        report.pop(key)
    return {**report, 'revisao': snapshot.revision, 'autoridade_inicializada': True,
            'relatorio_sql_validado': True, 'cadastro_json_lido': expected is not None,
            'conteudo_integral_confere_com_origem': True if expected is not None else None}


def _legacy_fingerprint(repo):
    state = []
    with repo._cursor() as cursor:
        for table in ('regionais', 'switches', 'sincronizacoes_switches'):
            cursor.execute('SELECT * FROM operacional.' + table)
            state.append(sorted(json.dumps(row, ensure_ascii=True, default=str) for row in cursor.fetchall()))
    return hashlib.sha256(json.dumps(state, ensure_ascii=True).encode()).digest()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--check-database', action='store_true')
    modes.add_argument('--rehearse-db', metavar='BANCO_ISOLADO')
    parser.add_argument('--source', type=Path, default=SOURCE_PATH)
    parser.add_argument('--allow-empty', action='store_true')
    parser.add_argument('--verify-source', action='store_true')
    parser.add_argument('--expected-digest')
    args = parser.parse_args(argv)
    stage, report = 'validacao_contexto', {}
    try:
        if (args.check_database or args.rehearse_db is not None) and not allowed_runtime():
            raise repository.SwitchObservationError()
        if args.verify_source and not args.check_database:
            raise repository.SwitchObservationError('dados_invalidos')
        if args.check_database:
            expected = build_snapshot(_read(args.source), allow_empty=args.allow_empty) if args.verify_source else None
            stage = 'conferencia_sql'
            report = {'modo': 'conferencia_sql_somente_leitura', 'postgresql_acessado': True,
                      **inspect_database(repository.SwitchObservationRepository(), expected=expected)}
        else:
            stage = 'leitura_origem'
            snapshot = build_snapshot(_read(args.source), allow_empty=args.allow_empty)
            report = dict(snapshot.summary)
            verify_current(args.source, snapshot)
            if args.rehearse_db is not None:
                stage = 'validacao_ensaio'
                if args.expected_digest != snapshot.digest:
                    raise repository.SwitchObservationError('conflito')
                repo = rehearsal_repository(args.rehearse_db)
                stage = 'conferencia_destino_isolado'
                if inspect_database(repo)['autoridade_inicializada']:
                    raise repository.SwitchObservationError('conflito')
                before = _legacy_fingerprint(repo)
                stage = 'ensaio_sql'
                result = repo.initialize(snapshot.payload, verify_source=lambda: verify_current(args.source, snapshot))
                if result.revision != 1 or result.payload != snapshot.payload:
                    raise repository.SwitchObservationError('conflito')
                stage = 'conferencia_rollback'
                if inspect_database(repo)['autoridade_inicializada'] or _legacy_fingerprint(repo) != before:
                    raise repository.SwitchObservationError('conflito')
                report.pop('cofre_acessado', None)
                report.update(modo='ensaio_sql_revertido', postgresql_acessado=True, revisao=1,
                              rollback_confirmado=True, commit_executado=False,
                              espelho_legado_preservado=True)
    except Exception as error:
        print(json.dumps({'modo': 'operacao_nao_confirmada', 'etapa': stage,
                          'codigo': error.code if isinstance(error, repository.SwitchObservationError) else 'indisponivel',
                          'carga_producao_disponivel': False, 'backend_alterado': False,
                          'orientacao': 'Nao repetir automaticamente; envie o retorno sanitizado.'}))
        return 1
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
