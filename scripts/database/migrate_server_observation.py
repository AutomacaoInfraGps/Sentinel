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


def inspect_database(repo, *, expected=None):
    try:
        repo.read()
    except repository.ServerObservationError as error:
        if error.code != 'nao_inicializado' or expected is not None:
            raise
        return {'autoridade_inicializada': False, 'destino_vazio': True,
                'cadastro_json_lido': False}
    snapshot, revision, targets = repo.read_bound(verify_projection=True)
    if expected is not None and snapshot.payload != expected:
        raise repository.ServerObservationError('conflito')
    report = source.simulate(snapshot.payload, now=datetime.now(timezone.utc), allow_empty=True)
    report.pop('cofre_acessado', None)
    report.update(modo='conferencia_sql_somente_leitura', postgresql_acessado=True,
                  autoridade_inicializada=True, relatorio_sql_validado=True,
                  projecao_normalizada_conferida=True, revisao=snapshot.revision,
                  revisao_cadastro_sql=revision, alvos_ativos=len(targets),
                  cadastro_json_lido=False, credencial_sql_existente_utilizada=True,
                  cadastro_regional_acessado=True, vinculos_com_cadastro_ou_sql_validados=True,
                  credenciais_servidores_acessadas=False,
                  alvos_sem_observacao=sum(repository._name(address) not in snapshot.payload for _, _, address in targets),
                  conteudo_integral_confere_com_origem=True if expected is not None else None)
    return report


def verify_native(payload, retired=None):
    native = {path.name: path for path in source._files(source.SOURCE_PATH)}
    withdrawn = {path.name: path for path in source._files(retired)} if retired is not None and retired.exists() else {}
    if set(native) & set(withdrawn) or set(native) | set(withdrawn) != set(payload):
        raise repository.ServerObservationError('conflito')
    for name, path in {**native, **withdrawn}.items():
        if source.load(source._read(path)) != payload[name]:
            raise repository.ServerObservationError('conflito')
    return {'origem_nativa_confere': True, 'arquivos_nativos_presentes': len(native),
            'arquivos_retirados_confirmados': len(withdrawn), 'arquivos_modificados': False}


def apply(repo, path, expected_digest):
    from services.server_observation_storage import enabled
    from scripts.database.migrate_vm_runtime import require_stopped_web
    payload = read_bundle(path)
    summary = source.simulate(payload, now=datetime.now(timezone.utc))
    if summary['digest_carga'] != expected_digest or enabled():
        raise repository.ServerObservationError('conflito')
    require_stopped_web()
    verify_native(payload)
    require_empty(repo)
    with repo._cursor() as cursor:
        cursor.execute(repository.CATALOG_SQL)
        row = cursor.fetchone()
        if row is None or len(row) != 3 or row[0] != 1:
            raise repository.ServerObservationError('conflito')
        revision = row[1]
    def verify():
        require_stopped_web()
        if enabled() or read_bundle(path) != payload:
            raise repository.ServerObservationError('conflito')
        verify_native(payload)
        return True
    result = repo.initialize(payload, expected_catalog_revision=revision, verify_source=verify)
    if result.revision != 1 or result.payload != payload:
        raise repository.ServerObservationError('conflito')
    summary.pop('cofre_acessado', None)
    summary.update(modo='carga_sql_confirmada', postgresql_acessado=True,
                   revisao=result.revision, revisao_cadastro_sql=revision,
                   commit_executado=True, projecao_normalizada_conferida=True,
                   credencial_sql_existente_utilizada=True)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--freeze-to', type=Path)
    modes.add_argument('--rehearse-db')
    modes.add_argument('--check-database', action='store_true')
    modes.add_argument('--apply', action='store_true')
    modes.add_argument('--verify-native', action='store_true')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--expected-digest')
    parser.add_argument('--verify-source', action='store_true')
    parser.add_argument('--retired-directory', type=Path)
    parser.add_argument('--writers-stopped', action='store_true')
    parser.add_argument('--runtime-account-confirmed', action='store_true')
    args = parser.parse_args(argv)
    stage, commit_possible = 'validacao_contexto', False
    try:
        sql_or_freeze = args.freeze_to is not None or args.rehearse_db is not None or args.check_database or args.apply or args.verify_native
        if sql_or_freeze and (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise ValueError()
        if args.verify_source and not args.check_database:
            raise ValueError()
        if args.retired_directory is not None and not args.verify_native:
            raise ValueError()
        if args.freeze_to is not None:
            if args.source is not None or args.expected_digest is not None:
                raise ValueError()
            stage = 'copia_restrita_origem'
            report = freeze(source.SOURCE_PATH, args.freeze_to)
            report.update(modo='copia_congelada_observacoes_servidores', arquivos_modificados=True,
                          arquivos_origem_modificados=False)
        elif args.check_database:
            stage = 'conferencia_sql'
            expected = read_bundle(args.source) if args.verify_source and args.source is not None else None
            if args.verify_source and expected is None:
                raise ValueError()
            report = inspect_database(repository.ServerObservationRepository(), expected=expected)
        elif args.verify_native:
            stage = 'conferencia_arquivos_nativos'
            if args.source is None:
                raise ValueError()
            report = verify_native(read_bundle(args.source), args.retired_directory)
        elif args.rehearse_db is not None or args.apply:
            if (args.source is None or not isinstance(args.expected_digest, str)
                    or not re.fullmatch('[0-9a-f]{64}', args.expected_digest)):
                raise ValueError()
            if args.apply:
                if not args.writers_stopped or not args.runtime_account_confirmed:
                    raise ValueError()
                # A reviewed frozen bundle must stay in a cutover folder, not a temp/current directory.
                parent = args.source.resolve().parent
                if (parent.parent != Path('E:/Sentinel/PostgreSQL/backups') or
                        not re.fullmatch('server-observation-cutover-[0-9]{8}_[0-9]{6}_[0-9]{3}', parent.name)
                        or args.source.name != 'observacoes-servidores-antes-corte.json'):
                    raise ValueError()
                stage = 'inicializacao_sql'
                commit_possible = True
                report = apply(repository.ServerObservationRepository(), args.source, args.expected_digest)
            else:
                repo = rehearsal_repository(args.rehearse_db)
                stage = 'ensaio_sql_isolado'
                report = rehearse(repo, args.source, args.expected_digest)
        else:
            stage = 'simulacao_copia'
            if args.source is None:
                raise ValueError()
            report = source.simulate(read_bundle(args.source), now=datetime.now(timezone.utc), allow_empty=True)
    except Exception:
        print(json.dumps({'modo': 'operacao_nao_confirmada', 'etapa': stage,
                          'backend_alterado': False,
                          'resultado_de_commit_incerto_possivel': commit_possible,
                          'commit_executado': None if commit_possible else False,
                          'dados_sensiveis_exportados': False}))
        return 1
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
