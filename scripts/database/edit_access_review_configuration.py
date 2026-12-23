"""Explicit SQL configuration editing with protected exports and optimistic revision checks."""

import argparse
import json
import os
from pathlib import Path
import re
import sys

ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))

from scripts.database import rehearse_access_review_configuration_history as historical
from services import access_review_configuration_repository as repository
from services import access_review_configuration_storage as storage


def require(value):
    if not value:raise repository.ConfigurationStoreError('conflito')


def assert_private(path):
    path=Path(path)
    require(path.is_absolute() and path.name=='configuracoes-edicao.json' and
            path.parent.parent==Path(r'E:\Sentinel\PostgreSQL\backups') and re.fullmatch(
                r'access-review-config-edit-[0-9]{8}_[0-9]{6}_[0-9]{3}',path.parent.name))
    storage._guard_path(path)
    require(path.parent.is_dir())
    historical.migration.private_source.assert_private_acl(path.parent,path)


def read_edit(path):
    raw=historical.migration.private_source.source.read_file(Path(path).parent,Path(path))
    require(len(raw)<=historical.MAX_BYTES)
    data=json.loads(raw.decode('utf-8-sig'),object_pairs_hook=storage._unique,
                    parse_constant=historical.audit.simulation.source.reject_constant)
    require(isinstance(data,dict) and set(data)=={'version','revision','payload'} and
            type(data['version']) is int and data['version']==1)
    repository._revision(data['revision'])
    repository.validate(data['payload'])
    return data


def export(repo,path):
    current=repo.read()
    require(current.origin=='sql')
    data={'version':1,'revision':current.revision,'payload':current.payload}
    with Path(path).open('xb') as stream:
        stream.write(json.dumps(data,ensure_ascii=True,allow_nan=False,indent=2).encode())
        stream.flush();os.fsync(stream.fileno())
    require(read_edit(path)==data)
    return {'modo':'exportacao_restrita_configuracao_sql','revisao':current.revision,'exportacao_confirmada':True,
            'gravacoes_sql_executadas':False}


def review(repo,path,expected_revision):
    repository._revision(expected_revision)
    data=read_edit(path)
    require(data['revision']==expected_revision)
    current=repo.read()
    require(current.revision==expected_revision)
    changed=[name for name in repository.SOURCES if current.payload[name]!=data['payload'][name]]
    require(read_edit(path)==data)
    return data,{'modo':'revisao_edicao_configuracao_sql','revisao_esperada':expected_revision,
                 'fontes_alteradas':changed,'gravacoes_sql_executadas':False}


def apply(repo,path,expected_revision):
    data,report=review(repo,path,expected_revision)
    if not report['fontes_alteradas']:
        return {**report,'modo':'edicao_configuracao_sql_sem_alteracoes','revisao':expected_revision}
    require(read_edit(path)==data)
    saved=repo.save(data['payload'],expected_revision=expected_revision)
    return {**report,'modo':'edicao_configuracao_sql_confirmada','revisao':saved.revision,
            'gravacoes_sql_executadas':True,'snapshots_anteriores_nao_alterados':True}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--export-to',type=Path)
    mode.add_argument('--review',type=Path)
    mode.add_argument('--apply',type=Path)
    parser.add_argument('--expected-revision',type=int)
    args=parser.parse_args(argv)
    attempted=False
    try:
        from scripts.database.postgresql_backup import runtime_guard
        runtime_guard()
        require(storage.enabled())
        path=args.export_to or args.review or args.apply
        assert_private(path)
        repo=repository.AccessReviewConfigurationRepository()
        if args.export_to:
            require(args.expected_revision is None)
            report=export(repo,path)
        else:
            require(args.expected_revision is not None)
            if args.review:_,report=review(repo,path,args.expected_revision)
            else:
                attempted=True
                report=apply(repo,path,args.expected_revision)
        report.update(configuracoes_json_de_origem_alteradas=False,jobs_executados=False,
                      cofre_das_ferramentas_acessado=False,valores_e_segredos_exportados_no_console=False)
    except Exception as error:
        print(json.dumps({'modo':'edicao_configuracao_sql_nao_confirmada',
            'codigo':error.code if isinstance(error,repository.ConfigurationStoreError) else 'indisponivel',
            'gravacao_pode_ter_sido_tentada':attempted,
            'orientacao':'Preserve arquivo; confira revisao SQL antes de repetir.'}))
        return 1
    print(json.dumps(report,indent=2,ensure_ascii=True))
    return 0


if __name__=='__main__':raise SystemExit(main())
