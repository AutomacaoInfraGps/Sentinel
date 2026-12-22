"""Exercise real permission consumers with synthetic data in an empty isolated authority."""

from copy import deepcopy
import argparse
from datetime import datetime
import importlib.util
import json
import re
from pathlib import Path
import sys
import tempfile
import types
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database import migrate_regional_access as migration
from services import regional_access_repository as repository
from services import regional_access_storage as storage

GROUP = 'GGS_SUPORTE_SYNTHETIC_SQL'
A, B, C, D = ('REG_SYNTHETIC_'+letter for letter in 'ABCD')


def require(value):
    if not value:
        raise repository.RegionalAccessError('conflito')


def synthetic_payload():
    return {'base': {GROUP: [A, B]}, 'mappings': {'mappings': {}, 'excluded': {}},
            'discovered': {'groups': {}}, 'audit': {'events': []}}


def validate_resume_checkpoint(snapshot):
    """Accept only the exact synthetic state after add/delete/restore, revision 5."""
    require(type(snapshot.revision) is int and snapshot.revision == 5)
    payload = repository.validate(snapshot.payload)
    pending = 'GGS_SUPORTE_SYNTHETIC_PENDING'

    def stamp(record, key, *, aware=False):
        raw = record.get(key)
        require(isinstance(raw, str))
        try:
            value = datetime.fromisoformat(raw)
        except (ValueError, TypeError):
            raise repository.RegionalAccessError('conflito') from None
        require((value.utcoffset() is not None) == aware)
        record[key] = '<timestamp>'

    try:
        mappings, discovered, audit = (payload[key] for key in ('mappings', 'discovered', 'audit'))
        groups = discovered['groups']
        require(groups[pending]['first_seen'] == groups[pending]['last_seen'])
        require(audit['updated_at'] == audit['events'][-1]['timestamp'])
        stamp(mappings, 'updated_at')
        stamp(groups[pending], 'first_seen')
        stamp(groups[pending], 'last_seen')
        stamp(groups[GROUP], 'approved_at')
        stamp(audit, 'updated_at', aware=True)
        for event in audit['events']:
            stamp(event, 'timestamp', aware=True)
    except (KeyError, IndexError, TypeError):
        raise repository.RegionalAccessError('conflito') from None
    events = []
    for action, old, new in (('add', '', C), ('delete', A, ''), ('restore', '', A)):
        events.append({'timestamp': '<timestamp>', 'actor': 'synthetic-author',
                       'actor_display': 'synthetic-display', 'source_ip': '',
                       'action': action, 'group': GROUP, 'old_regional': old, 'new_regional': new})
    expected = {'base': {GROUP: [A, B]},
                'mappings': {'mappings': {GROUP: [C]}, 'excluded': {}, 'updated_at': '<timestamp>'},
                'discovered': {'groups': {
                    pending: {'first_seen': '<timestamp>', 'last_seen': '<timestamp>', 'status': 'pending'},
                    GROUP: {'status': 'approved', 'approved_regional': C, 'approved_at': '<timestamp>'}}},
                'audit': {'events': events, 'updated_at': '<timestamp>'}}
    require(payload == expected)


def diagnostic(error):
    """Types and SQLSTATE only; never include exception messages or source data."""
    chain = []
    cause = error
    for _ in range(8):
        if cause is None:
            break
        state = getattr(cause, 'sqlstate', None)
        name = type(cause).__name__
        chain.append({'tipo': name if re.fullmatch('[A-Za-z_][A-Za-z_0-9]{0,79}', name) else 'Exception',
                      'sqlstate': state if isinstance(state, str) and re.fullmatch('[A-Z0-9]{5}', state) else None})
        cause = cause.__context__
    return chain


def isolated_repository(database):
    if not isinstance(database, str) or not migration.DATABASE.fullmatch(database):
        raise repository.RegionalAccessError('dados_invalidos')

    def connection(*, read_only):
        from scripts.database.postgresql_backup import runtime_guard
        from services.operational_postgres_credentials import read_collector_password
        import psycopg
        runtime_guard()
        return psycopg.connect(host='127.0.0.1', port=5433, dbname=database,
                               user='sentinel_collector', password=read_collector_password(),
                               connect_timeout=5, autocommit=False,
                               options='-c search_path=pg_catalog -c timezone=UTC')

    def identity(cursor):
        cursor.execute('SELECT current_database(), current_user, inet_server_port()')
        if cursor.fetchone() != (database, 'sentinel_collector', 5433):
            raise repository.RegionalAccessError('conflito')

    return repository.RegionalAccessRepository(connection_factory=connection, identity_validator=identity)


def load_consumers(root):
    spec = importlib.util.spec_from_file_location('_isolated_regional_access', ROOT/'regional_access.py')
    module = importlib.util.module_from_spec(spec)
    # Avoid config.py, application startup, AD and report-directory creation.
    with patch.dict(sys.modules, {'config': types.SimpleNamespace(PROJECT_ROOT=root)}):
        spec.loader.exec_module(module)
    return module


def exercise(repo, root, *, resume_revision=None, progress=None):
    def mark(stage):
        if progress is not None:
            progress(stage)

    mark('conferencia_checkpoint' if resume_revision is not None else 'conferencia_autoridade_vazia')
    if resume_revision is not None:
        require(type(resume_revision) is int and resume_revision == 5)
        validate_resume_checkpoint(repo.read())
    else:
        migration.require_empty(repo)
    def other_tables():
        return [item for item in migration.fingerprint(repo)
                if (item['schema'], item['table']) != ('operacional', 'regional_access_runtime')]
    mark('conferencia_tabelas_inicial')
    previous_tables = other_tables()
    if resume_revision is None:
        mark('inicializacao_sintetica')
        initialized = repo.initialize(synthetic_payload())
        require(initialized.payload == synthetic_payload())
    mark('importacao_consumidores')
    access = load_consumers(root)
    with patch.object(storage, 'ROOT', root), patch.object(storage, 'enabled', return_value=True), \
            patch.object(storage, 'RegionalAccessRepository', return_value=repo):
        def change(action, **kwargs):
            return access.change_group_mapping(action, GROUP, actor='synthetic-author',
                                               actor_display='synthetic-display', **kwargs)

        def allowed():
            return access.access_scope([GROUP], [A, B, C, D])['allowed']

        if resume_revision is None:
            mark('leitura_base')
            require(allowed() == {A, B})
            mark('descoberta_pendente')
            access.observe_support_groups(['GGS_SUPORTE_SYNTHETIC_PENDING'])
            require(access.access_scope(['GGS_SUPORTE_SYNTHETIC_PENDING'])['allowed'] == set())
            require(len(access.pending_group_suggestions([A, B])) == 1)
            mark('adicao_vinculo')
            change('add', regional=C)
            require(allowed() == {A, B, C})
            mark('exclusao_vinculo')
            change('delete', old_regional=A)
            require(allowed() == {B, C})
            mark('restauracao_vinculo')
            change('restore', old_regional=A)
        mark('revalidacao_checkpoint')
        validate_resume_checkpoint(repo.read())
        require(allowed() == {A, B, C})
        if resume_revision is not None:
            require(access.access_scope(['GGS_SUPORTE_SYNTHETIC_PENDING'])['allowed'] == set())
            require(len(access.pending_group_suggestions([A, B])) == 1)
        mark('edicao_vinculo')
        original_save = repo.save
        def save_edit(payload, *, expected_revision):
            # A new concurrent revision must not turn a resume into a replay.
            require(expected_revision == 5)
            return original_save(payload, expected_revision=expected_revision)
        with patch.object(repo, 'save', side_effect=save_edit):
            change('update', old_regional=C, regional=D)
        mark('conferencia_edicao_e_auditoria')
        require(allowed() == {A, B, D})
        saved = repo.read()
        require([event['action'] for event in saved.payload['audit']['events']] ==
                ['add', 'delete', 'restore', 'update'])
        require(saved.payload['discovered']['groups'][GROUP]['approved_regional'] == D)
        require(access.mapping_audit_log()[0]['action'] == 'update')
        inventory = access.group_mapping_inventory([A, B, C, D])
        require({row['regional'] for row in inventory if row['active']} == {A, B, D})

        mark('falha_sintetica_de_auditoria')
        before = repo.read()
        with patch.object(access, 'record_mapping_audit', side_effect=RuntimeError('Synthetic audit failure')) as audit:
            try:
                change('delete', old_regional=A)
            except RuntimeError:
                pass
            else:
                raise repository.RegionalAccessError('conflito')
            audit.assert_called_once()
        after = repo.read()
        require(after.revision == before.revision and after.payload == before.payload)

        # Force two independently committed SQL revisions to race. The staged
        # binding must lose its CAS rather than overwrite the other connection.
        mark('disputa_entre_conexoes')
        try:
            with storage.operation(write=True):
                change('delete', old_regional=A)
                concurrent = deepcopy(before.payload)
                concurrent['discovered']['updated_at'] = 'synthetic-concurrent-change'
                repo.save(concurrent, expected_revision=before.revision)
        except repository.RegionalAccessError as error:
            require(error.code == 'conflito')
        else:
            raise repository.RegionalAccessError('conflito')
        after = repo.read()
        require(after.revision == before.revision+1 and after.payload == concurrent)
        require(allowed() == {A, B, D})
        mark('indisponibilidade_sintetica')
        with patch.object(repo, 'read', side_effect=repository.RegionalAccessError()):
            try:
                access.access_scope(['DOMAIN ADMINS'], [A, B])
            except repository.RegionalAccessError:
                pass
            else:
                raise repository.RegionalAccessError('conflito')
        require(not list(root.iterdir()))
    mark('conferencia_tabelas_final')
    require(other_tables() == previous_tables)
    return {'leitores_e_base_sql_conferidos': True, 'adicao_exclusao_restauracao_edicao_conferidas': True,
            'descoberta_nao_concede_acesso': True, 'auditoria_e_vinculos_na_mesma_revisao': True,
            'falha_de_auditoria_preserva_estado': True, 'disputa_entre_conexoes_conferida': True,
            'indisponibilidade_sem_fallback_conferida': True, 'arquivos_locais_nao_criados': True,
            'dados_sinteticos_mantidos_somente_no_isolado': True,
            'outras_tabelas_preservadas': True, 'revisao_final': after.revision,
            'retomado_da_revisao': resume_revision, 'checkpoint_integral_validado': True,
            'escopo_conferencia_outras_tabelas': 'inicio_e_fim_desta_execucao'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True)
    parser.add_argument('--resume-revision', type=int, choices=[5])
    args = parser.parse_args(argv)
    state = {'stage': 'validacao_contexto'}
    def progress(stage):
        state['stage'] = stage
    try:
        from scripts.database.postgresql_backup import runtime_guard
        runtime_guard()
        repo = isolated_repository(args.database)
        progress('criacao_pasta_temporaria')
        with tempfile.TemporaryDirectory(prefix='regional-access-consumers-', dir=ROOT/'instance') as temporary:
            result = exercise(repo, Path(temporary), resume_revision=args.resume_revision, progress=progress)
        report = {**result, 'modo': 'ensaio_consumidores_permissoes_regionais_sql_isolado',
                  'banco_isolado': args.database, 'backend_producao_alterado': False,
                  'regras_producao_alteradas': False, 'ad_consultado': False,
                  'grupos_codigos_autores_ips_e_segredos_exportados': False}
    except Exception as error:
        report = {'modo': 'ensaio_consumidores_permissoes_regionais_nao_confirmado', 'etapa': state['stage'],
                  'codigo': error.code if isinstance(error, repository.RegionalAccessError) else 'indisponivel',
                  'diagnostico': diagnostic(error),
                  'backend_producao_alterado': False,
                  'orientacao': 'Preserve o banco isolado; nao repetir nem ativar automaticamente.'}
        print(json.dumps(report))
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
