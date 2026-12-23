"""Freeze historical configuration provenance; insert and roll back only in an isolated database."""

import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import sys
from uuid import UUID

ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))

from scripts.database import audit_access_review_legacy_configuration as audit
from scripts.database import migrate_access_review_configuration as migration
from services import access_review_configuration_repository as repository
from services import access_review_configuration_storage as storage

MAX_BYTES=16*1024**2
READ_SQL=('SELECT execution_id,version,origem_tipo,origem_revisao,estado FROM '
          'operacional.access_review_execution_configuration ORDER BY execution_id')


def require(condition):
    if not condition:raise repository.ConfigurationStoreError('conflito')


def paths_for(root,identifier,pointer):
    root=Path(root).absolute()
    paths={root/'runtime/c'/identifier}
    if pointer is not None:
        require(isinstance(pointer,str) and bool(pointer) and not any(ord(c)<32 for c in pointer))
        relative=Path(pointer)
        require(not relative.is_absolute() and not relative.drive and
                not any(part in ('.','..') or ':' in part for part in relative.parts))
        require(any(part in (identifier,str(UUID(identifier))) for part in relative.parts))
        paths.add(root/relative)
    for short,long in audit.AREAS:
        for suffix in ('h','home'):
            paths.add(root/'runtime/e'/identifier/short/suffix)
            paths.add(root/'dados/recuperacao'/str(UUID(identifier))/long/suffix)
    return sorted(paths)


def collect(root,jobs,executions):
    require(len(jobs)<=audit.MAX_RECORDS and len(executions)<=audit.MAX_RECORDS)
    pointers={}
    for identifier,state,pointer in jobs:
        require(state in ('completed','failed'))
        key=UUID(str(identifier)).hex
        require(key not in pointers)
        pointers[key]=pointer
    for identifier in executions:pointers.setdefault(UUID(str(identifier)).hex,None)
    records=[]
    for identifier,pointer in sorted(pointers.items()):
        copies=[]
        for path in paths_for(root,identifier,pointer):
            status,payload=audit.candidate(root,path)
            require(status in ('ausente','confirmada'))
            if payload is not None:copies.append(payload)
        # Different recovery/collection copies are ambiguous, never merged.
        require(not copies or all(copy==copies[0] for copy in copies))
        records.append({'execution_id':identifier,'origin':'legacy_copy' if copies else 'legacy_missing',
                        'payload':copies[0] if copies else None})
    return validate({'version':1,'records':records})


def validate(bundle):
    require(isinstance(bundle,dict) and set(bundle)=={'version','records'} and
            type(bundle['version']) is int and bundle['version']==1 and isinstance(bundle['records'],list))
    require(len(bundle['records'])<=audit.MAX_RECORDS*2)
    seen=set()
    for row in bundle['records']:
        require(isinstance(row,dict) and set(row)=={'execution_id','origin','payload'})
        identifier=row['execution_id']
        require(isinstance(identifier,str) and re.fullmatch('[0-9a-f]{32}',identifier) is not None)
        require(identifier not in seen);seen.add(identifier)
        if row['origin']=='legacy_copy':repository.validate(row['payload'])
        else:require(row['origin']=='legacy_missing' and row['payload'] is None)
    require(len(json.dumps(bundle,ensure_ascii=True,allow_nan=False).encode())<=MAX_BYTES)
    return deepcopy(bundle)


def read_bundle(path):
    raw=migration.private_source.source.read_file(Path(path).parent,Path(path))
    require(len(raw)<=MAX_BYTES)
    return validate(json.loads(raw.decode('utf-8'),object_pairs_hook=audit.simulation.source.unique,
                               parse_constant=audit.simulation.source.reject_constant))


def summary(bundle):
    records=validate(bundle)['records']
    return {'execucoes_anteriores':len(records),
            'configuracoes_preservadas':sum(row['origin']=='legacy_copy' for row in records),
            'configuracoes_ausentes_identificadas':sum(row['origin']=='legacy_missing' for row in records),
            'revisoes_sql_nao_inventadas':True,'configuracao_atual_nao_utilizada':True,
            'comparacao_integral_entre_copias_confirmada':True}


def freeze(path,*,root=storage.DATA_ROOT):
    require(not storage.enabled())
    jobs,executions,schemas=audit.read_history()
    require(not any(schemas.values()))
    payload=collect(root,jobs,executions)
    # Recheck both source metadata and every bounded configuration file.
    require(audit.read_history()==(jobs,executions,schemas))
    require(collect(root,jobs,executions)==payload)
    raw=json.dumps(payload,ensure_ascii=True,allow_nan=False).encode()
    with Path(path).open('xb') as stream:
        stream.write(raw);stream.flush();os.fsync(stream.fileno())
    require(read_bundle(path)==payload)
    return {**summary(payload),'modo':'copia_restrita_configuracoes_historicas_revisao_acessos',
            'copia_integral_relegida_confere':True,'arquivos_origem_modificados':False,
            'snapshot_atomico_entre_fontes':False}


def insert_records(cursor,bundle):
    records=validate(bundle)['records']
    expected=[]
    for row in records:
        raw=None if row['payload'] is None else json.dumps(row['payload'],ensure_ascii=True,allow_nan=False)
        cursor.execute('INSERT INTO operacional.access_review_execution_configuration '
                       '(execution_id,version,origem_tipo,origem_revisao,estado) '
                       'VALUES (%s,1,%s,NULL,%s::jsonb) '
                       'RETURNING execution_id,version,origem_tipo,origem_revisao,estado',
                       (row['execution_id'],row['origin'],raw))
        expected_row=(row['execution_id'],1,row['origin'],None,row['payload'])
        require(cursor.fetchone()==expected_row)
        expected.append(expected_row)
    cursor.execute(READ_SQL)
    actual={row[0]:row for row in cursor.fetchall()}
    require(all(actual.get(row[0])==row for row in expected))


def rehearse(repo,path):
    bundle=read_bundle(path)
    before=migration.fingerprint(repo)
    with repo.cursor(write=True) as cursor:
        cursor.execute("SET LOCAL statement_timeout='30s'")
        insert_records(cursor,bundle)
        require(read_bundle(path)==bundle)
    require(migration.fingerprint(repo)==before)
    return {**summary(bundle),'modo':'ensaio_configuracoes_historicas_sql_revertido',
            'returning_e_select_integrais_conferidos':True,'rollback_confirmado':True,
            'commit_dados_executado':False,'todas_tabelas_preservadas':True,'tabelas_conferidas':len(before),
            'backend_producao_alterado':False,'schema_somente_no_isolado':True}


def assert_private_path(path):
    path=Path(path)
    backup=Path(r'E:\Sentinel\PostgreSQL\backups')
    require(path.is_absolute() and path.name=='configuracoes-historicas.json' and
            path.parent.parent==backup and re.fullmatch(
                r'access-review-config-history-[0-9]{8}_[0-9]{6}_[0-9]{3}',path.parent.name))
    storage._guard_path(path)
    require(path.parent.is_dir())
    migration.private_source.assert_private_acl(path.parent,path)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--freeze-to',type=Path)
    mode.add_argument('--rehearse-db')
    parser.add_argument('--source',type=Path)
    args=parser.parse_args(argv)
    try:
        from scripts.database.postgresql_backup import runtime_guard
        runtime_guard()
        if args.freeze_to:
            require(args.source is None)
            assert_private_path(args.freeze_to)
            report=freeze(args.freeze_to)
        else:
            require(args.source is not None)
            assert_private_path(args.source)
            report=rehearse(migration.rehearsal_repository(args.rehearse_db),args.source)
        report.update(jobs_executados=False,automate_acionado=False,backend_producao_alterado=False,
                      documentos_manifests_e_cofre_das_ferramentas_lidos=False,
                      nomes_ids_enderecos_contas_caminhos_e_segredos_exportados=False)
    except Exception as error:
        print(json.dumps({'modo':'ensaio_configuracoes_historicas_nao_confirmado',
            'codigo':error.code if isinstance(error,repository.ConfigurationStoreError) else 'indisponivel',
            'backend_producao_alterado':False,'jobs_executados':False,
            'orientacao':'Preserve copia e banco isolado. Nao repetir automaticamente.'}))
        return 1
    print(json.dumps(report,indent=2,ensure_ascii=True))
    return 0


if __name__=='__main__':raise SystemExit(main())
