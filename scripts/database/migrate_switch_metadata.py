"""Controlled switch metadata load. Default: simulation, no SQL or activation."""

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

from services import switch_metadata_repository as repository
from services import switch_metadata_storage as storage

REHEARSAL_NAME = re.compile(r'sentinel_switch_metadata_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}')


@dataclass(frozen=True, repr=False)
class Snapshot:
    payload: dict
    source_hash: bytes
    digest: str

    def summary(self):
        return {'digest_carga': self.digest, 'registros_metadados': len(self.payload),
                'cores_declarados': sum(record.get('is_core') is True for record in self.payload.values()),
                'identidades_modelos_locais_e_segredos_exportados': False,
                'vinculos_com_inventario_validados': False, 'aliases_fundidos': False,
                'datas_textuais_preservadas': True, 'configuracao_alterada': False,
                'arquivo_origem_modificado': False, 'coletor_executado': False,
                'equipamentos_consultados': False}


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError()
        result[key] = value
    return result


def build_snapshot(raw, *, allow_empty=False):
    try:
        if not isinstance(raw, bytes) or not raw or len(raw) > 8_000_000:
            raise ValueError()
        payload = repository.validate_metadata(json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique))
        if not payload and not allow_empty:
            raise ValueError()
        canonical = json.dumps(payload, ensure_ascii=True, sort_keys=True, allow_nan=False,
                               separators=(',', ':')).encode()
        return Snapshot(payload, hashlib.sha256(raw).digest(), hashlib.sha256(canonical).hexdigest())
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise repository.SwitchMetadataError('dados_invalidos') from None


def verify_current(path, snapshot):
    if hashlib.sha256(path.read_bytes()).digest() != snapshot.source_hash:
        raise repository.SwitchMetadataError('conflito')


def allowed_runtime():
    return (os.environ.get('COMPUTERNAME', '').upper() == 'RIGEL'
            and os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() == 'production')


def rehearsal_repository(database, *, connection_factory=None):
    if not isinstance(database, str) or not REHEARSAL_NAME.fullmatch(database):
        raise repository.SwitchMetadataError('dados_invalidos')

    def identity(cursor):
        cursor.execute('SELECT current_database(),current_user,inet_server_port()')
        if cursor.fetchone() != (database, 'sentinel_collector', 5433):
            raise repository.SwitchMetadataError()

    def connect(*, read_only=False):
        import psycopg
        from core.secret_store import JsonSecretStore
        from services.operational_postgres import SECRET_REFERENCE
        secret = JsonSecretStore().get(SECRET_REFERENCE)
        try:
            return psycopg.connect(host='127.0.0.1', port=5433, dbname=database,
                user='sentinel_collector', password=secret, connect_timeout=3,
                application_name='sentinel_switch_metadata_rehearsal', options='-c search_path=pg_catalog')
        finally:
            secret = None

    @contextmanager
    def rollback_connection(*, read_only=False):
        connection = (connection_factory or connect)(read_only=read_only)
        try:
            if connection.autocommit is not False:
                raise repository.SwitchMetadataError('conflito')
            yield connection
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()

    return repository.SwitchMetadataRepository(connection_factory=rollback_connection,
                                               identity_validator=identity)


def inspect_database(repo, *, expected=None):
    try:
        snapshot = repo.read()
    except repository.SwitchMetadataError as error:
        if error.code != 'nao_inicializado' or expected is not None:
            raise
        return {'autoridade_inicializada': False, 'destino_vazio': True, 'cadastro_json_lido': False}
    if expected is not None and snapshot.payload != expected.payload:
        raise repository.SwitchMetadataError('conflito')
    source = build_snapshot(json.dumps(snapshot.payload, ensure_ascii=True).encode(), allow_empty=True)
    return {**source.summary(), 'revisao': snapshot.revision, 'autoridade_inicializada': True,
            'conteudo_sql_validado': True, 'cadastro_json_lido': expected is not None,
            'conteudo_integral_confere_com_origem': True if expected is not None else None}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--check-database', action='store_true')
    modes.add_argument('--rehearse-db', metavar='BANCO_ISOLADO')
    modes.add_argument('--apply', action='store_true')
    parser.add_argument('--source', type=Path, default=storage.SOURCE_PATH)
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
            raise repository.SwitchMetadataError()
        if args.verify_source and not args.check_database:
            raise repository.SwitchMetadataError('dados_invalidos')
        if args.rehearse_db is not None and not REHEARSAL_NAME.fullmatch(args.rehearse_db):
            raise repository.SwitchMetadataError('dados_invalidos')
        if args.check_database:
            expected = None
            if args.verify_source:
                stage = 'leitura_origem'
                expected = build_snapshot(args.source.read_bytes(), allow_empty=args.allow_empty)
            stage = 'conferencia_sql'
            report = {'modo': 'conferencia_sql_somente_leitura', 'postgresql_acessado': True,
                      **inspect_database(repository.SwitchMetadataRepository(), expected=expected)}
        else:
            stage = 'configuracao_backend'
            if storage.enabled():
                raise repository.SwitchMetadataError('conflito')
            stage = 'leitura_origem'
            snapshot = build_snapshot(args.source.read_bytes(), allow_empty=args.allow_empty)
            report = {'modo': 'simulacao_sem_banco', 'postgresql_acessado': False, **snapshot.summary()}
            if args.apply or args.rehearse_db is not None:
                stage = 'validacao_confirmacoes'
                if args.expected_digest != snapshot.digest:
                    raise repository.SwitchMetadataError('conflito')
                if args.apply:
                    storage._canonical(args.source)
                    if not args.writers_stopped or not args.runtime_account_confirmed:
                        raise repository.SwitchMetadataError('conflito')
                    stage = 'verificacao_web_parada'
                    from scripts.database.migrate_vm_runtime import require_stopped_web
                    require_stopped_web()
                def verify():
                    if storage.enabled():
                        raise repository.SwitchMetadataError('conflito')
                    verify_current(args.source, snapshot)
                verify()
                stage = 'inicializacao_sql'
                repo = (rehearsal_repository(args.rehearse_db) if args.rehearse_db is not None
                        else repository.SwitchMetadataRepository())
                commit_possible = args.apply
                result = repo.initialize(snapshot.payload, verify_source=verify)
                if result.revision != 1 or result.payload != snapshot.payload:
                    raise repository.SwitchMetadataError('conflito')
                if args.rehearse_db is not None:
                    stage = 'conferencia_rollback'
                    if inspect_database(repo)['autoridade_inicializada']:
                        raise repository.SwitchMetadataError('conflito')
                report.update(modo='carga_sql_confirmada' if args.apply else 'ensaio_sql_revertido',
                              postgresql_acessado=True, revisao=1, commit_executado=args.apply,
                              rollback_confirmado=not args.apply)
    except Exception as error:
        print(json.dumps({'modo': 'operacao_nao_confirmada', 'etapa': stage,
            'codigo': error.code if isinstance(error, repository.SwitchMetadataError) else 'indisponivel',
            'resultado_de_commit_incerto_possivel': commit_possible,
            'orientacao': 'Nao repetir carga sem conferencia. Nenhum backend foi ativado.'}))
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
