"""Prepare the reviewed VM cutover. Default: local simulation, no SQL or writes."""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import errno
import hashlib
import json
import os
from pathlib import Path
import socket
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.import_switch_catalog import _load
from services import vm_repository as repository
from services import vm_storage

SOURCE_PATH = ROOT / 'data/vms.json'
LOCK = (0x564D5254, 37)
TABLES = ('vm_runtime_ativacao', 'vm_runtime_cadastro', 'vm_runtime_declaracoes', 'vm_runtime_acesso')
FAILURE_STAGES = frozenset({'validacao_contexto', 'configuracao_backend', 'leitura_origem',
    'validacao_confirmacoes', 'verificacao_web_parada', 'inicializacao_sql', 'conferencia_sql',
    'ensaio_rollback', 'bloqueio_importacao', 'contagens_destino', 'gravar_marcador', 'conferir_marcador'})


def failure_details(exc, stage):
    result = {'etapa': stage, 'codigo': exc.code if isinstance(exc, repository.VMRepositoryError)
              else 'indisponivel', 'sqlstate': None}
    visited = set()
    while exc is not None and id(exc) not in visited and len(visited) < 16:
        visited.add(id(exc))
        nested_stage = getattr(exc, 'initialization_stage', None)
        if isinstance(nested_stage, str) and nested_stage in FAILURE_STAGES:
            result['etapa'] = nested_stage
        state = getattr(exc, 'sqlstate', None)
        if isinstance(state, str) and re.fullmatch('[0-9A-Z]{5}', state):
            result['sqlstate'] = state
        exc = exc.__cause__ or exc.__context__
    return result


def _execute_initialization(cursor, stage, sql, params=None):
    try:
        return cursor.execute(sql, params)
    except Exception as exc:
        error = repository.VMRepositoryError('conflito' if getattr(exc, 'sqlstate', None) == '23505'
                                             else 'indisponivel')
        error.initialization_stage = stage
        raise error from exc


@dataclass(frozen=True, repr=False)
class InitialVM:
    catalog: dict
    declarations: dict
    credentials: repository.VMCredentials | None


@dataclass(frozen=True, repr=False)
class Snapshot:
    records: tuple
    digest: str
    source_hash: bytes

    def summary(self):
        return {'digest_carga': self.digest, 'digest_nao_inclui_valores_de_credenciais': True,
                'vms': len(self.records),
                'com_credenciais': sum(item.credentials is not None for item in self.records),
                'com_declaracoes': sum(bool(item.declarations) for item in self.records),
                'datas_sem_fuso_preservadas_sem_conversao': True,
                'campos_desconhecidos_nao_descartados': True}


def build_snapshot(raw, *, allow_empty=False):
    if not isinstance(raw, bytes) or len(raw) > 8_000_000:
        raise repository.VMRepositoryError('dados_invalidos')
    try:
        payload = _load(raw)
    except ValueError:
        raise repository.VMRepositoryError('dados_invalidos') from None
    if not isinstance(payload, list) or (not payload and not allow_empty) or len(payload) > 1000:
        raise repository.VMRepositoryError('dados_invalidos')
    records, ids, ips = [], set(), set()
    allowed = repository.CATALOG_FIELDS | repository.DECLARATION_FIELDS | {'username', 'password'}
    for item in payload:
        if not isinstance(item, dict) or set(item) - allowed:
            raise repository.VMRepositoryError('dados_invalidos')
        catalog = repository.validate_catalog({key: value for key, value in item.items()
                                               if key in repository.CATALOG_FIELDS}, 'REG_RIO_DE_JANEIRO')
        # Initial import remains restricted to the previously reviewed RJ binding.
        if catalog['id'] in ids or catalog['ip'] in ips:
            raise repository.VMRepositoryError('conflito')
        ids.add(catalog['id'])
        ips.add(catalog['ip'])
        declarations = repository.validate_declarations({key: value for key, value in item.items()
                                                         if key in repository.DECLARATION_FIELDS}, 'legado_json')
        access = None
        if 'username' in item or 'password' in item:
            username, password = item.get('username'), item.get('password')
            repository._text(username, 2000)
            if not isinstance(password, str) or not password or '\x00' in password or len(password) > 65536:
                raise repository.VMRepositoryError('dados_invalidos')
            access = repository.VMCredentials(username, password)
        records.append(InitialVM(catalog, declarations, access))
    records.sort(key=lambda record: record.catalog['id'])
    # Do not publish a password-bearing source hash or an offline password verifier.
    public = [{'cadastro': record.catalog, 'declaracoes': record.declarations,
               'credenciais_presentes': record.credentials is not None} for record in records]
    digest = hashlib.sha256(repository._json(public).encode()).hexdigest()
    return Snapshot(tuple(records), digest, hashlib.sha256(raw).digest())


def verify_current(path, snapshot):
    if hashlib.sha256(path.read_bytes()).digest() != snapshot.source_hash:
        raise repository.VMRepositoryError('conflito')


def initialize(repo, snapshot, verify_source, *, allow_empty=False):
    """One transaction including marker; no commit/retry per VM, no filesystem writes."""
    if (repo._require_activation or not isinstance(snapshot, Snapshot)
            or (not snapshot.records and not allow_empty)
            or len(snapshot.digest) != 64 or any(value not in '0123456789abcdef' for value in snapshot.digest)):
        raise repository.VMRepositoryError('dados_invalidos')
    protected = [(item, repo._seal(item.catalog['id'], item.credentials) if item.credentials else None)
                 for item in snapshot.records]
    verify_source()
    with repo._cursor(write=True) as cursor:
        _execute_initialization(cursor, 'bloqueio_importacao', 'SELECT pg_try_advisory_xact_lock(%s,%s)', LOCK)
        if cursor.fetchone() != (True,):
            raise repository.VMRepositoryError('conflito')
        for table in TABLES:
            _execute_initialization(cursor, 'contagens_destino', 'SELECT count(*) FROM operacional.' + table)
            if cursor.fetchone() != (0,):
                raise repository.VMRepositoryError('conflito')
        if snapshot.records:
            repo._regional(cursor, 'REG_RIO_DE_JANEIRO')
        for item, blob in protected:
            catalog = item.catalog
            vm_id = catalog['id']
            cursor.execute('INSERT INTO operacional.vm_runtime_cadastro (id,ip,codigo_regional,cadastro) VALUES (%s,%s::inet,%s,%s::jsonb)',
                           (vm_id, catalog['ip'], 'REG_RIO_DE_JANEIRO', repository._json(catalog)))
            if item.declarations:
                cursor.execute('INSERT INTO operacional.vm_runtime_declaracoes (vm_id,campos,origem,ip_declarado) VALUES (%s,%s::jsonb,%s,%s::inet)',
                               (vm_id, repository._json(item.declarations), 'legado_json', catalog['ip']))
            if blob is not None:
                cursor.execute('INSERT INTO operacional.vm_runtime_acesso (vm_id,mecanismo,credencial) VALUES (%s,%s,%s)',
                               (vm_id, repo._mechanism(), blob))
            stored = repo._read(cursor, vm_id)
            if (stored.catalog != catalog or stored.revision != 1 or stored.declarations != item.declarations
                    or stored.credential_available != (blob is not None)):
                raise repository.VMRepositoryError('conflito')
            if blob is not None:
                cursor.execute('SELECT mecanismo,credencial FROM operacional.vm_runtime_acesso WHERE vm_id=%s', (vm_id,))
                if repo._unseal(vm_id, cursor.fetchone()) != item.credentials:
                    raise repository.VMRepositoryError('credencial_indisponivel')
        verify_source()
        _execute_initialization(cursor, 'gravar_marcador',
                                'INSERT INTO operacional.vm_runtime_ativacao (id,version,digest_inicial) VALUES (1,1,%s)',
                                (snapshot.digest,))
        _execute_initialization(cursor, 'conferir_marcador',
                                'SELECT version,digest_inicial FROM operacional.vm_runtime_ativacao WHERE id=1')
        if cursor.fetchone() != (1, snapshot.digest):
            raise repository.VMRepositoryError('conflito')
        verify_source()
    return snapshot.summary()


def diagnose_empty(snapshot, verify_source, *, connection_factory=None):
    """Exercise only empty initialization; always roll back, never enter a committing context."""
    if not isinstance(snapshot, Snapshot) or snapshot.records:
        raise repository.VMRepositoryError('dados_invalidos')
    factory = connection_factory or repository._default_connection

    @contextmanager
    def rollback_connection(*, read_only=False):
        connection = factory(read_only=read_only)
        try:
            if connection.autocommit is not False:
                raise repository.VMRepositoryError('conflito')
            yield connection
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()

    repo = repository.VMRepository(connection_factory=rollback_connection)
    initialize(repo, snapshot, verify_source, allow_empty=True)
    return {**snapshot.summary(), 'rollback_confirmado': True, 'commit_executado': False}


def inspect(repo, *, check_credentials=False):
    """SQL-only audit; does not open the legacy file, alter flags or contact VMs."""
    with repo._cursor() as cursor:
        cursor.execute('SELECT version,digest_inicial FROM operacional.vm_runtime_ativacao WHERE id=1')
        marker = cursor.fetchone()
        if (marker is None or len(marker) != 2 or marker[0] != 1 or not isinstance(marker[1], str)
                or len(marker[1]) != 64 or any(value not in '0123456789abcdef' for value in marker[1])):
            raise repository.VMRepositoryError()
        cursor.execute(repository.READ_SQL + ' ORDER BY c.id COLLATE "C"')
        records = [repository._decode(row) for row in cursor.fetchall()]
        checked = 0
        for record in records:
            repo._regional(cursor, record.regional_code)
            if check_credentials and record.credential_available:
                cursor.execute('SELECT mecanismo,credencial FROM operacional.vm_runtime_acesso WHERE vm_id=%s', (record.catalog['id'],))
                repo._unseal(record.catalog['id'], cursor.fetchone())
                checked += 1
    return {'vms_confirmadas': len(records), 'com_credenciais': sum(record.credential_available for record in records),
            'credenciais_decifradas_nesta_conta': checked,
            'teste_credenciais_solicitado': check_credentials,
            'declaracoes_do_ip_atual': sum(record.declaration_ip == record.catalog['ip'] for record in records),
            'marcador_sql_presente': True, 'cadastro_json_lido': False}


def allowed_runtime():
    return (os.environ.get('COMPUTERNAME', '').upper() == 'RIGEL'
            and os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() == 'production')


def require_stopped_web():
    with socket.socket() as probe:
        probe.settimeout(2)
        if probe.connect_ex(('127.0.0.1', 5000)) not in {errno.ECONNREFUSED, 10061}:
            raise repository.VMRepositoryError('conflito')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true')
    mode.add_argument('--check-database', action='store_true')
    mode.add_argument('--diagnose-empty', action='store_true',
                      help='Exercise empty SQL initialization with mandatory rollback, without stopping web.')
    parser.add_argument('--check-credentials', action='store_true')
    parser.add_argument('--source', type=Path, default=SOURCE_PATH)
    parser.add_argument('--expected-digest')
    parser.add_argument('--writers-stopped', action='store_true')
    parser.add_argument('--runtime-account-confirmed', action='store_true')
    parser.add_argument('--initialize-empty', action='store_true',
                        help='Confirm an explicitly empty source list; never import records in this mode.')
    args = parser.parse_args(argv)
    stage = 'validacao_contexto'
    try:
        if (args.check_credentials and not args.check_database) or (args.initialize_empty and args.check_database):
            raise repository.VMRepositoryError('dados_invalidos')
        if args.diagnose_empty and (args.initialize_empty or args.check_credentials):
            raise repository.VMRepositoryError('dados_invalidos')
        if (args.apply or args.check_database or args.diagnose_empty) and not allowed_runtime():
            raise repository.VMRepositoryError()
        if args.check_database:
            stage = 'conferencia_sql'
            report = {'modo': 'conferencia_sql_somente_leitura', 'postgresql_acessado': True,
                      **inspect(repository.VMRepository(), check_credentials=args.check_credentials)}
        else:
            stage = 'configuracao_backend'
            if vm_storage.enabled():
                raise repository.VMRepositoryError('conflito')
            stage = 'leitura_origem'
            snapshot = build_snapshot(args.source.read_bytes(), allow_empty=args.initialize_empty or args.diagnose_empty)
            if (args.initialize_empty or args.diagnose_empty) and snapshot.records:
                raise repository.VMRepositoryError('dados_invalidos')
            report = {'modo': 'simulacao_sem_banco', 'postgresql_acessado': False, **snapshot.summary()}
            if args.diagnose_empty:
                stage = 'ensaio_rollback'
                report.update(diagnose_empty(snapshot, lambda: verify_current(args.source, snapshot)))
                report.update(modo='ensaio_sql_vazio_revertido', postgresql_acessado=True)
            if args.apply:
                stage = 'validacao_confirmacoes'
                if (not args.writers_stopped or not args.runtime_account_confirmed
                        or args.expected_digest != snapshot.digest):
                    raise repository.VMRepositoryError('conflito')
                stage = 'verificacao_web_parada'
                require_stopped_web()
                stage = 'inicializacao_sql'
                initialize(repository.VMRepository(), snapshot, lambda: verify_current(args.source, snapshot),
                           allow_empty=args.initialize_empty)
                report.update(modo='inicializacao_sql_vazia_confirmada' if args.initialize_empty else
                              'carga_sql_primaria_confirmada', postgresql_acessado=True)
        print(json.dumps({**report, 'configuracao_alterada': False, 'arquivo_origem_modificado': False,
                          'identidades_ips_credenciais_e_hashes_de_segredos_exportados': False,
                          'equipamentos_consultados': False, 'coletor_executado': False,
                          'declaracoes_nao_comprovam_medicao_real': True}, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({'modo': 'operacao_nao_confirmada',
                          'erro': 'Confira contexto, privilegios, conta Windows, origem e estado SQL. Nao repetir carga sem conferencia.',
                          **failure_details(exc, stage),
                          'resultado_de_commit_incerto_possivel': stage == 'inicializacao_sql'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
