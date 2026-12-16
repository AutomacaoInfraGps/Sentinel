"""Freeze native ICMP evidence or rehearse its SQL authority with mandatory rollback."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database import audit_server_observation_source as source
from services import server_observation_repository as repository

REHEARSAL_NAME = re.compile(r'sentinel_server_observation_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}')


def read_bundle(path):
    source._plain_path(path)
    with path.open('rb') as stream:
        raw = stream.read(source.MAX_TOTAL_BYTES + 1)
    if len(raw) > source.MAX_TOTAL_BYTES:
        raise ValueError()
    def invalid(value):
        raise ValueError()
    payload = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=source._unique_object,
                         parse_constant=invalid)
    return repository.validate_observations(payload)


def freeze(directory, destination):
    paths = source._files(directory)
    raw, payloads, total = {}, {}, 0
    for path in paths:
        content = source._read(path)
        total += len(content)
        if total > source.MAX_TOTAL_BYTES:
            raise ValueError()
        raw[path.name] = content
        payloads[path.name] = source.load(content)
    report = source.simulate(payloads, now=datetime.now(timezone.utc))
    if ([p.name for p in source._files(directory)] != [p.name for p in paths]
            or any(source._read(path) != raw[path.name] for path in paths)):
        raise ValueError()
    source._plain_path(destination.parent)
    # The calling PowerShell script creates a restricted backup directory first.
    encoded = json.dumps(payloads, ensure_ascii=True, allow_nan=False).encode()
    if len(encoded) > source.MAX_TOTAL_BYTES:
        raise ValueError()
    with destination.open('xb') as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())
    if read_bundle(destination) != payloads:
        raise ValueError()
    return report


def rehearsal_repository(database, *, connection_factory=None):
    if not isinstance(database, str) or not REHEARSAL_NAME.fullmatch(database):
        raise repository.ServerObservationError('dados_invalidos')

    def identity(cursor):
        cursor.execute('SELECT current_database(),current_user,inet_server_port()')
        if cursor.fetchone() != (database, 'sentinel_collector', 5433):
            raise repository.ServerObservationError()

    def connect(*, read_only=False):
        import psycopg
        from core.secret_store import JsonSecretStore
        from services.operational_postgres import SECRET_REFERENCE
        secret = JsonSecretStore().get(SECRET_REFERENCE)
        try:
            return psycopg.connect(host='127.0.0.1', port=5433, dbname=database,
                user='sentinel_collector', password=secret, connect_timeout=3,
                application_name='sentinel_server_observation_rehearsal', options='-c search_path=pg_catalog')
        finally:
            secret = None

    @contextmanager
    def rollback_connection(*, read_only=False):
        connection = (connection_factory or connect)(read_only=read_only)
        try:
            if connection.autocommit is not False:
                raise repository.ServerObservationError('conflito')
            yield connection
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()

    return repository.ServerObservationRepository(connection_factory=rollback_connection,
                                                   identity_validator=identity)


def fingerprint(repo):
    state = []
    with repo._cursor() as cursor:
        for table in ('estrutura_regional_runtime', 'servidores',
                      'fontes_conectividade_servidores', 'conectividade_servidores',
                      'sincronizacoes_conectividade_servidores'):
            cursor.execute('SELECT * FROM operacional.' + table)
            state.append(sorted(json.dumps(row, ensure_ascii=True, default=str) for row in cursor.fetchall()))
    return hashlib.sha256(json.dumps(state, ensure_ascii=True).encode()).digest()


def require_empty(repo):
    try:
        repo.read()
    except repository.ServerObservationError as error:
        if error.code == 'nao_inicializado':
            return
        raise
    raise repository.ServerObservationError('conflito')


def rehearse(repo, path, expected_digest):
    payload = read_bundle(path)
    report = source.simulate(payload, now=datetime.now(timezone.utc))
    if report['digest_carga'] != expected_digest:
        raise repository.ServerObservationError('conflito')
    require_empty(repo)
    before = fingerprint(repo)
    with repo._cursor() as cursor:
        cursor.execute(repository.CATALOG_SQL)
        row = cursor.fetchone()
        if row is None or len(row) != 3 or row[0] != 1:
            raise repository.ServerObservationError('conflito')
        revision = row[1]
    saved = repo.initialize(payload, expected_catalog_revision=revision,
                           verify_source=lambda: read_bundle(path) == payload)
    if saved.revision != 1 or saved.payload != payload:
        raise repository.ServerObservationError('conflito')
    require_empty(repo)
    if fingerprint(repo) != before:
        raise repository.ServerObservationError('conflito')
    report.pop('cofre_acessado', None)
    report.update(modo='ensaio_sql_revertido', postgresql_acessado=True,
                  credencial_sql_existente_utilizada=True, revisao=1,
                  revisao_cadastro_sql=revision, rollback_confirmado=True, commit_executado=False,
                  cadastro_regional_acessado=True, vinculos_com_cadastro_ou_sql_validados=True,
                  arquivos_fora_dos_alvos_atuais_identificados=True,
                  projecao_normalizada_conferida=True,
                  cadastro_e_espelho_anteriores_preservados=True, backend_alterado=False)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--freeze-to', type=Path)
    modes.add_argument('--rehearse-db')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--expected-digest')
    args = parser.parse_args(argv)
    stage = 'validacao_contexto'
    try:
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise ValueError()
        if args.freeze_to is not None:
            if args.source is not None or args.expected_digest is not None:
                raise ValueError()
            stage = 'copia_restrita_origem'
            report = freeze(source.SOURCE_PATH, args.freeze_to)
            report.update(modo='copia_congelada_observacoes_servidores', arquivos_modificados=True,
                          arquivos_origem_modificados=False)
        else:
            if (args.source is None or not isinstance(args.expected_digest, str)
                    or not re.fullmatch('[0-9a-f]{64}', args.expected_digest)):
                raise ValueError()
            repo = rehearsal_repository(args.rehearse_db)
            stage = 'ensaio_sql_isolado'
            report = rehearse(repo, args.source, args.expected_digest)
    except Exception:
        print(json.dumps({'modo': 'operacao_nao_confirmada', 'etapa': stage,
                          'backend_alterado': False, 'commit_executado': False,
                          'dados_sensiveis_exportados': False}))
        return 1
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
