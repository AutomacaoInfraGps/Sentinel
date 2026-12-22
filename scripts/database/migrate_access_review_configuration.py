"""Freeze configurations and rehearse a rollback only in a new isolated database."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))

from scripts.database import migrate_regional_access as private_source
from scripts.database import simulate_access_review_configuration as simulation
from services import access_review_configuration_repository as repository

DATABASE = re.compile(r'sentinel_access_review_config_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}')


def checked_digest(payload, expected):
    if not isinstance(expected,str) or not re.fullmatch('[0-9a-f]{64}',expected):
        raise repository.ConfigurationStoreError('dados_invalidos')
    if repository.public_digest(payload) != expected:
        raise repository.ConfigurationStoreError('conflito')


def read_bundle(path):
    path=Path(path)
    raw=private_source.source.read_file(path.parent,path)
    if len(raw)>repository.MAX_BYTES:
        raise repository.ConfigurationStoreError('dados_invalidos')
    return repository.validate(json.loads(raw.decode('utf-8'),object_pairs_hook=private_source.source.unique,
                                          parse_constant=private_source.source.reject))


def freeze(path,expected,*,root=simulation.source.DATA_ROOT):
    payload=simulation.read_sources(root)
    checked_digest(payload,expected)
    raw=json.dumps(payload,ensure_ascii=True,allow_nan=False).encode('utf-8')
    if len(raw)>repository.MAX_BYTES:
        raise repository.ConfigurationStoreError('dados_invalidos')
    with Path(path).open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    if read_bundle(path)!=payload:
        raise repository.ConfigurationStoreError('conflito')
    return {**simulation.summarize(payload),'modo':'copia_congelada_configuracoes_revisao_acessos',
            'arquivos_modificados':True,'arquivos_origem_modificados':False,
            'copia_integral_relegida_confere':True}


def assert_private_path(path):
    path=Path(path)
    backup=Path(r'E:\Sentinel\PostgreSQL\backups')
    if (not path.is_absolute() or path.name!='configuracoes-revisao-acessos.json' or
            path.parent.parent!=backup or not re.fullmatch(
                r'access-review-config-rehearsal-[0-9]{8}_[0-9]{6}_[0-9]{3}',path.parent.name)):
        raise repository.ConfigurationStoreError('dados_invalidos')
    for parent in (backup.parent.parent,backup.parent,backup,path.parent):
        info=parent.lstat()
        if not parent.is_dir() or parent.is_symlink() or getattr(info,'st_file_attributes',0)&0x400:
            raise repository.ConfigurationStoreError('dados_invalidos')
    private_source.assert_private_acl(path.parent,path)


def rehearsal_repository(database,*,connection_factory=None):
    if not isinstance(database,str) or not DATABASE.fullmatch(database):
        raise repository.ConfigurationStoreError('dados_invalidos')
    rereads=[]

    def connect(*,read_only):
        from scripts.database.postgresql_backup import runtime_guard
        from services.operational_postgres_credentials import read_collector_password
        import psycopg
        runtime_guard()
        return psycopg.connect(host='127.0.0.1',port=5433,dbname=database,
            user='sentinel_collector',password=read_collector_password(),connect_timeout=5,
            autocommit=False,options='-c search_path=pg_catalog -c timezone=UTC')

    @contextmanager
    def rollback_only(*,read_only):
        db=(connection_factory or connect)(read_only=read_only)
        try:
            if db.autocommit is not False:
                raise repository.ConfigurationStoreError('dados_invalidos')
            # Never enter the connection context: psycopg commits on normal exit.
            yield db
            if not read_only:
                with db.cursor() as cursor:
                    cursor.execute(repository.READ_SQL)
                    rereads.append(repository._decode(cursor.fetchone()))
        finally:
            try:
                db.rollback()
            finally:
                db.close()

    def identity(cursor):
        cursor.execute('SELECT current_database(), current_user, inet_server_port()')
        if cursor.fetchone()!=(database,'sentinel_collector',5433):
            raise repository.ConfigurationStoreError('conflito')

    repo=repository.AccessReviewConfigurationRepository(connection_factory=rollback_only,identity_validator=identity)
    repo._rehearsal_rereads=rereads
    return repo


def require_empty(repo):
    try:
        repo.read()
    except repository.ConfigurationStoreError as error:
        if error.code=='nao_inicializado':
            return
        raise
    raise repository.ConfigurationStoreError('conflito')


def fingerprint(repo):
    from scripts.database.postgresql_backup import table_fingerprints
    with repo.cursor() as cursor:
        cursor.execute("SET LOCAL statement_timeout='30s'")
        return table_fingerprints(cursor)


def rehearse(repo,path,expected):
    payload=read_bundle(path)
    checked_digest(payload,expected)
    require_empty(repo)
    before=fingerprint(repo)
    repo._rehearsal_rereads.clear()
    saved=repo.initialize(payload,verify_source=lambda:read_bundle(path)==payload)
    if (saved.revision!=1 or saved.payload!=payload or repo._rehearsal_rereads!=[saved]):
        raise repository.ConfigurationStoreError('conflito')
    require_empty(repo)
    if fingerprint(repo)!=before:
        raise repository.ConfigurationStoreError('conflito')
    return {**simulation.summarize(payload),'modo':'ensaio_configuracoes_revisao_acessos_sql_revertido',
            'postgresql_acessado':True,'cofre_acessado':True,'credencial_sql_existente_utilizada':True,
            'credenciais_das_ferramentas_acessadas':False,
            'conteudo_integral_retornado_confere':True,'select_integral_antes_rollback_confere':True,
            'revisao':saved.revision,'rollback_confirmado':True,'commit_dados_executado':False,
            'autoridade_isolada_vazia_apos_rollback':True,'tabelas_anteriores_preservadas':True,
            'tabelas_conferidas':len(before),'schema_somente_no_banco_isolado':True,
            'web_pad_e_escritores_alterados':False}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    modes=parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--freeze-to',type=Path)
    modes.add_argument('--rehearse-db')
    parser.add_argument('--source',type=Path)
    parser.add_argument('--expected-digest',required=True)
    args=parser.parse_args(argv)
    stage='validacao_contexto'
    try:
        from scripts.database.postgresql_backup import runtime_guard
        runtime_guard()
        if args.freeze_to:
            if args.source:
                raise repository.ConfigurationStoreError('dados_invalidos')
            assert_private_path(args.freeze_to)
            stage='copia_restrita'
            report=freeze(args.freeze_to,args.expected_digest)
        else:
            if not args.source:
                raise repository.ConfigurationStoreError('dados_invalidos')
            assert_private_path(args.source)
            stage='ensaio_isolado'
            report=rehearse(rehearsal_repository(args.rehearse_db),args.source,args.expected_digest)
    except Exception as error:
        print(json.dumps({'modo':'ensaio_configuracoes_revisao_acessos_nao_confirmado','etapa':stage,
                          'codigo':error.code if isinstance(error,repository.ConfigurationStoreError) else 'indisponivel',
                          'backend_alterado':False,'configuracoes_producao_alteradas':False,
                          'orientacao':'Preserve a copia e o banco isolado. Nao repetir automaticamente.'}))
        return 1
    print(json.dumps(report,indent=2,ensure_ascii=True,allow_nan=False))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
