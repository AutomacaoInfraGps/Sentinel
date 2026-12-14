"""Controlled regional load. Default: simulation, no SQL, vault writes or activation."""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.import_switch_catalog import _load
from services import regional_structure_repository as repository
from services import regional_structure_storage as storage

REHEARSAL_NAME = re.compile(r'sentinel_regional_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}')


@dataclass(frozen=True, repr=False)
class Snapshot:
    payload: dict = field(repr=False)
    source_hash: bytes = field(repr=False)
    digest: str
    regionals: int
    servers: int
    links: int
    references: tuple = field(repr=False)

    def summary(self):
        return {'digest_carga': self.digest, 'regionais': self.regionals,
                'servidores': self.servers, 'links_com_coleta_confirmada': self.links,
                'referencias_cofre': len(self.references), 'datas_declaradas_preservadas': True,
                'digest_limitado_a_projecoes_e_referencias': True,
                'identidades_ips_referencias_e_segredos_exportados': False,
                'configuracao_alterada': False, 'arquivo_origem_modificado': False,
                'coletor_executado': False, 'equipamentos_consultados': False}


def build_snapshot(raw, *, allow_empty=False):
    if not isinstance(raw, bytes) or not raw or len(raw) > 8_000_000:
        raise repository.RegionalStructureError('dados_invalidos')
    try:
        payload = repository.validate_structure(_load(raw))
        if not payload['regionais'] and not allow_empty:
            raise repository.RegionalStructureError('dados_invalidos')
        servers = repository._server_projection(payload)
        links = repository._link_projection(payload, servers.published_at)
    except ValueError:
        raise repository.RegionalStructureError('dados_invalidos') from None
    references = tuple(sorted(set(storage._references(payload))))
    # Never publish an offline verifier of arbitrary legacy fields or credential values.
    public = (1, servers.published_at, servers.regionals, servers.servers,
              links.rows if links else (), references)
    canonical = json.dumps(public, ensure_ascii=True, sort_keys=True, allow_nan=False,
                           default=lambda value: value.isoformat(), separators=(',', ':')).encode()
    return Snapshot(payload, hashlib.sha256(raw).digest(), hashlib.sha256(canonical).hexdigest(),
                    len(servers.regionals), len(servers.servers), len(links.rows) if links else 0,
                    references)


def verify_current(path, snapshot):
    if hashlib.sha256(Path(path).read_bytes()).digest() != snapshot.source_hash:
        raise repository.RegionalStructureError('conflito')


def verify_references(snapshot, *, store=None):
    if not snapshot.references:
        return 0
    if store is None:
        from core.secret_store import JsonSecretStore
        store = JsonSecretStore()
    values = store.get_many(snapshot.references)
    if (set(values) != set(snapshot.references)
            or any(not isinstance(value, str) or not value for value in values.values())):
        raise repository.RegionalStructureError()
    return len(values)


def inspect_database(repo, *, expected_payload=None):
    from scripts.database.audit_server_postgres import _read_rows, compare_rows
    from scripts.database.audit_link_postgres import FIELDS
    from services.link_reader import prepare_primary_snapshot
    with repo._cursor() as cursor:
        cursor.execute(repository.READ_SQL)
        authority = repository._decode(cursor.fetchone())
        if expected_payload is not None and authority.payload != expected_payload:
            raise repository.RegionalStructureError('conflito')
        source = build_snapshot(json.dumps(authority.payload, ensure_ascii=True).encode(), allow_empty=True)
        server_projection = repository._server_projection(authority.payload)
        comparison = compare_rows(server_projection, *_read_rows(cursor))
        if not comparison['cadastro_publicado_confere_com_sql']:
            raise repository.RegionalStructureError('conflito')
        fields = ','.join('ip::text' if name == 'ip' else name for name in FIELDS)
        cursor.execute('SELECT ' + fields + ',presente_no_snapshot FROM operacional.links_internet')
        rows = cursor.fetchall()
        cursor.execute('SELECT codigo_regional,id_origem,coletado_em,conteudo_sha256 '
                       'FROM operacional.sincronizacoes_links')
        markers = cursor.fetchall()
        from datetime import datetime, timezone
        links = prepare_primary_snapshot(authority.payload, rows, markers, datetime.now(timezone.utc))
    result = {**source.summary(), 'revisao': authority.revision, 'cadastro_sql_confere': True,
              'links_atuais_validados': len(links), 'cadastro_json_lido': False}
    if expected_payload is not None:
        result.update(conteudo_integral_confere_com_origem=True, cadastro_json_lido=True)
    return result


def allowed_runtime():
    return (os.environ.get('COMPUTERNAME', '').upper() == 'RIGEL'
            and os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() == 'production')


def rehearsal_repository(database, *, connection_factory=None):
    if not isinstance(database, str) or not REHEARSAL_NAME.fullmatch(database):
        raise repository.RegionalStructureError('dados_invalidos')

    def identity(cursor):
        cursor.execute('SELECT current_database(),current_user,inet_server_port()')
        if cursor.fetchone() != (database, 'sentinel_collector', 5433):
            raise repository.RegionalStructureError()

    def connect(*, read_only=False):
        import psycopg
        from core.secret_store import JsonSecretStore
        from services.operational_postgres import SECRET_REFERENCE
        secret = JsonSecretStore().get(SECRET_REFERENCE)
        try:
            return psycopg.connect(host='127.0.0.1', port=5433, dbname=database,
                user='sentinel_collector', password=secret, connect_timeout=3,
                application_name='sentinel_regional_rehearsal', options='-c search_path=pg_catalog')
        finally:
            secret = None

    @contextmanager
    def rollback_connection(*, read_only=False):
        connection = (connection_factory or connect)(read_only=read_only)
        try:
            if connection.autocommit is not False:
                raise repository.RegionalStructureError('conflito')
            yield connection
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()

    return repository.RegionalStructureRepository(connection_factory=rollback_connection,
                                                   identity_validator=identity)


def failure_details(error, stage, commit_possible):
    from services.link_reader import LinkReadError
    state = None
    web_reason = None
    link_reason = None
    seen = set()
    current = error
    while current is not None and id(current) not in seen and len(seen) < 16:
        seen.add(id(current))
        if isinstance(current, LinkReadError):
            link_reason = current.code
        candidate = getattr(current, 'sqlstate', None)
        if isinstance(candidate, str) and re.fullmatch('[0-9A-Z]{5}', candidate):
            state = candidate
        reason = getattr(current, 'web_stop_reason', None)
        if reason in {'listener_ativo', 'processo_web_ou_monitor_ativo', 'consulta_windows_inconclusiva',
                      'sondagem_inconclusiva'}:
            web_reason = reason
        current = current.__cause__ or current.__context__
    result = {'modo': 'operacao_nao_confirmada', 'etapa': stage,
            'codigo': error.code if isinstance(error, repository.RegionalStructureError) else 'indisponivel',
            'sqlstate': state, 'resultado_de_commit_incerto_possivel': commit_possible,
            'orientacao': 'Nao repetir gravacao sem conferencia SQL; nenhum backend e ativado pelo script.'}
    if web_reason is not None:
        result['diagnostico_web'] = web_reason
    if link_reason is not None:
        result['diagnostico_links'] = link_reason
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check-database', action='store_true')
    mode.add_argument('--rehearse-db', metavar='BANCO_ISOLADO')
    mode.add_argument('--apply', action='store_true')
    parser.add_argument('--source', type=Path, default=storage.SOURCE_PATH)
    parser.add_argument('--expected-digest')
    parser.add_argument('--writers-stopped', action='store_true')
    parser.add_argument('--runtime-account-confirmed', action='store_true')
    parser.add_argument('--verify-source', action='store_true',
                        help='With --check-database, compare the complete canonical source without writing.')
    args = parser.parse_args(argv)
    stage, commit_possible = 'validacao_contexto', False
    try:
        sql = args.check_database or args.rehearse_db is not None or args.apply
        if args.verify_source and not args.check_database:
            raise repository.RegionalStructureError('dados_invalidos')
        if sql and not allowed_runtime():
            raise repository.RegionalStructureError()
        if args.rehearse_db is not None and not REHEARSAL_NAME.fullmatch(args.rehearse_db):
            raise repository.RegionalStructureError('dados_invalidos')
        if args.check_database:
            stage = 'conferencia_sql'
            expected = None
            if args.verify_source:
                storage.require_canonical_source(args.source)
                expected = build_snapshot(args.source.read_bytes()).payload
            repo = repository.RegionalStructureRepository()
            checked = (inspect_database(repo, expected_payload=expected) if args.verify_source
                       else inspect_database(repo))
            report = {'modo': 'conferencia_sql_somente_leitura', 'postgresql_acessado': True,
                      **checked}
        else:
            stage = 'configuracao_backend'
            if storage.enabled():
                raise repository.RegionalStructureError('conflito')
            stage = 'leitura_origem'
            snapshot = build_snapshot(args.source.read_bytes())
            report = {'modo': 'simulacao_sem_banco', 'postgresql_acessado': False, **snapshot.summary()}
            if args.apply or args.rehearse_db is not None:
                stage = 'validacao_confirmacoes'
                if args.expected_digest != snapshot.digest:
                    raise repository.RegionalStructureError('conflito')
                if args.apply:
                    storage.require_canonical_source(args.source)
                    if not args.writers_stopped or not args.runtime_account_confirmed:
                        raise repository.RegionalStructureError('conflito')
                    stage = 'verificacao_web_parada'
                    from scripts.database.migrate_vm_runtime import require_stopped_web
                    require_stopped_web()
                stage = 'conferencia_referencias_cofre'
                verify_references(snapshot)
                verify_current(args.source, snapshot)
                stage = 'inicializacao_sql'
                repo = (rehearsal_repository(args.rehearse_db) if args.rehearse_db is not None
                        else repository.RegionalStructureRepository())
                commit_possible = args.apply
                result = repo.initialize(snapshot.payload,
                    verify_source=lambda: verify_current(args.source, snapshot))
                if result.revision != 1 or result.payload != snapshot.payload:
                    raise repository.RegionalStructureError('conflito')
                report.update(modo='carga_sql_confirmada' if args.apply else 'ensaio_sql_revertido',
                              postgresql_acessado=True, revisao=1,
                              rollback_confirmado=not args.apply, commit_executado=args.apply)
    except Exception as error:
        print(json.dumps(failure_details(error, stage, commit_possible), ensure_ascii=True))
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
