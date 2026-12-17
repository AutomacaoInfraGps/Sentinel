"""Freeze and rehearse the full UniFi snapshot; production activation is not implemented."""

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

from scripts.database import audit_unifi_observation_source as source
from services import unifi_observation_repository as repository

REHEARSAL_NAME = re.compile(r'sentinel_unifi_observation_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}')


def read_bundle(path):
    return repository.validate_snapshot(source.load(source.read(path)))


def freeze(destination):
    group = source.load(source.read(source.SOURCE_PATH))
    report = source.simulate(group, now=datetime.now(timezone.utc))
    if source.load(source.read(source.SOURCE_PATH)) != group:
        raise ValueError()
    # The caller creates and restricts the destination directory first.
    with destination.open('xb') as stream:
        stream.write(json.dumps(group, sort_keys=True, ensure_ascii=True, allow_nan=False).encode())
        stream.flush()
        os.fsync(stream.fileno())
    if read_bundle(destination) != group:
        raise ValueError()
    return {**report, 'modo': 'copia_congelada_observacoes_unifi',
            'arquivo_origem_modificado': False, 'arquivos_modificados': True, 'copia_criada': True}


def rehearsal_repository(database, *, connection_factory=None):
    if not isinstance(database, str) or not REHEARSAL_NAME.fullmatch(database):
        raise repository.UniFiObservationError('dados_invalidos')

    def identity(cursor):
        cursor.execute('SELECT current_database(),current_user,inet_server_port()')
        if cursor.fetchone() != (database, 'sentinel_collector', 5433):
            raise repository.UniFiObservationError()

    def connect(*, read_only=False):
        import psycopg
        from core.secret_store import JsonSecretStore
        from services.operational_postgres import SECRET_REFERENCE
        secret = JsonSecretStore().get(SECRET_REFERENCE)
        try:
            return psycopg.connect(host='127.0.0.1', port=5433, dbname=database,
                user='sentinel_collector', password=secret, connect_timeout=3,
                application_name='sentinel_unifi_observation_rehearsal', options='-c search_path=pg_catalog')
        finally:
            secret = None

    @contextmanager
    def rollback_connection(*, read_only=False):
        connection = (connection_factory or connect)(read_only=read_only)
        try:
            if connection.autocommit is not False:
                raise repository.UniFiObservationError('conflito')
            yield connection
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()

    return repository.UniFiObservationRepository(connection_factory=rollback_connection, identity_validator=identity)


def fingerprint(repo):
    state = []
    with repo._cursor() as cursor:
        for table in ('estrutura_regional_runtime', 'regionais', 'controladoras_unifi', 'sites_unifi', 'aps_unifi',
                      'sincronizacoes_aps', 'wlans_unifi', 'sincronizacoes_wlans',
                      'fontes_radios_unifi', 'recebimentos_radios_unifi', 'configuracoes_radios_unifi',
                      'estatisticas_radios_unifi', 'sincronizacoes_radios_unifi'):
            cursor.execute('SELECT * FROM operacional.' + table)
            state.append(sorted(json.dumps(row, ensure_ascii=True, default=str) for row in cursor.fetchall()))
    return hashlib.sha256(json.dumps(state, ensure_ascii=True).encode()).digest()


def require_empty(repo):
    try:
        repo.read()
    except repository.UniFiObservationError as error:
        if error.code == 'nao_inicializado':
            return
        raise
    raise repository.UniFiObservationError('conflito')


def rehearse(repo, path, expected_digest):
    payload = read_bundle(path)
    report = source.simulate(payload, now=datetime.now(timezone.utc))
    if report['digest_carga'] != expected_digest:
        raise repository.UniFiObservationError('conflito')
    require_empty(repo)
    before = fingerprint(repo)
    saved = repo.initialize(payload, verify_source=lambda: read_bundle(path) == payload)
    if saved.revision != 1 or saved.payload != payload:
        raise repository.UniFiObservationError('conflito')
    require_empty(repo)
    if fingerprint(repo) != before:
        raise repository.UniFiObservationError('conflito')
    report.pop('cofre_acessado', None)
    return {**report, 'modo': 'ensaio_sql_revertido', 'postgresql_acessado': True,
            'credencial_sql_existente_utilizada': True, 'revisao': 1,
            'rollback_confirmado': True, 'commit_executado': False,
            'cadastro_e_espelhos_anteriores_preservados': True,
            'arquivo_origem_modificado': False, 'projecoes_normalizadas_conferidas': True,
            'catalogo_regional_acessado': True}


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
            stage = 'copia_restrita_snapshot_unifi'
            report = freeze(args.freeze_to)
        else:
            if (args.source is None or not isinstance(args.expected_digest, str)
                    or not re.fullmatch('[0-9a-f]{64}', args.expected_digest)):
                raise ValueError()
            repo = rehearsal_repository(args.rehearse_db)
            stage = 'ensaio_sql_isolado'
            report = rehearse(repo, args.source, args.expected_digest)
    except Exception as error:
        print(json.dumps({'modo': 'operacao_nao_confirmada', 'etapa': stage,
            'codigo': error.code if isinstance(error, repository.UniFiObservationError) else 'indisponivel',
            'backend_alterado': False, 'commit_executado': False, 'dados_sensiveis_exportados': False}))
        return 1
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
