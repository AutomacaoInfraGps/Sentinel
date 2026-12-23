"""Guarded production activation and read-only resume; never automatically reload uncertain data."""

import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import sys

ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))

from scripts.database import access_review_configuration_cutover as core
from scripts.database import rehearse_access_review_configuration_consumers as consumers
from services import access_review_configuration_repository as repository
from services import access_review_configuration_storage as storage
from services import access_review_history_storage as history_storage

require=core.require


def private_source(path,kind):
    path=Path(path)
    require(path.is_absolute() and path.name=='configuracoes-corte.json' and
            path.parent.parent==Path(r'E:\Sentinel\PostgreSQL\backups') and
            re.fullmatch('access-review-config-'+kind+r'-[0-9]{8}_[0-9]{6}_[0-9]{3}',path.parent.name))
    storage._guard_path(path)
    require(path.parent.is_dir())
    core.historical.migration.private_source.assert_private_acl(path.parent,path)
    return path


def compatible_flags(*,absent=False):
    for path,raw in ((storage.REQUIRED_PATH,b'{"version":1}'),(storage.CONFIG_PATH,b'{"backend":"postgresql"}')):
        storage._guard_path(path)
        if os.path.lexists(path):
            require(not absent and path.is_file() and path.stat().st_size==len(raw) and path.read_bytes()==raw)


def require_stopped():
    # Includes listener/process/task fences used by the history cutover.
    from scripts.database.migrate_access_review_history import require_stopped as stop_guard
    stop_guard()


def schema(cursor):
    cursor.execute("SELECT to_regclass('operacional.access_review_configuration_runtime') IS NOT NULL,"
                   "to_regclass('operacional.access_review_execution_configuration') IS NOT NULL,"
                   "EXISTS(SELECT 1 FROM pg_attribute WHERE attrelid=to_regclass('operacional.access_review_execution_configuration') "
                   "AND attname='origem_tipo' AND NOT attisdropped),"
                   "to_regprocedure('operacional.purge_access_review_execution_configuration(text)') IS NOT NULL")
    present=cursor.fetchone()
    require(present is not None and len(present)==4 and all(type(value) is bool for value in present))
    if not any(present):return 'ausente'
    require(all(present))
    return 'presente'


def review(path,live):
    compatible_flags(absent=True)
    path=private_source(path,'final-rehearsal')
    bundle=core.read_bundle(path)
    stamp=path.parent.name.removeprefix('access-review-config-final-rehearsal-')
    isolated=consumers.committed_repository('sentinel_access_review_config_rehearsal_'+stamp)
    # Verify the retained native proof without rerunning any rehearsal or edit.
    with isolated.cursor() as cursor:
        require(schema(cursor)=='presente')
        cursor.execute(repository.READ_SQL)
        snapshot=repository._decode(cursor.fetchone())
        require(snapshot.revision==3 and snapshot.payload==bundle['master'])
        cursor.execute(core.historical.READ_SQL)
        expected=sorted((row['execution_id'],1,row['origin'],None,row['payload']) for row in bundle['history']['records'])
        require(cursor.fetchall()==expected and core.metadata(cursor)==bundle['metadata'])
    current=core.live_bundle(live)
    # 052 is preserved, not imported. Its bookkeeping revision may advance
    # while every configuration and binding consumed by this import stays equal.
    # Capture the fresh revision, then require it exactly under the write fence.
    require(current['metadata']['revision']>=bundle['metadata']['revision'])
    expected=deepcopy(bundle)
    expected['metadata']['revision']=current['metadata']['revision']
    require(current==expected)
    return current


def load(path):return core.read_bundle(private_source(path,'cutover'))


def source_equal(repo,path,bundle):
    compatible_flags()
    require(load(path)==bundle and core.live_bundle(repo,require_legacy=False)==bundle)
    return True


def check_database(repo,*,source=None,require_selected=False):
    with repo.cursor() as cursor:
        state=schema(cursor)
        if state=='ausente':
            require(source is None and not require_selected)
            return {'modo':'conferencia_configuracoes_sql_somente_leitura','schema_sql':'ausente',
                    'postgresql_acessado':True,'autoridade_inicializada':False,'relatorio_sql_validado':False}
        if source is not None:
            bundle=load(source)
            snapshot=core.checked(cursor,bundle)
            details=core.summary(bundle)
        else:
            cursor.execute(repository.READ_SQL)
            snapshot=repository._decode(cursor.fetchone())
            cursor.execute('SELECT origem_tipo,count(*) FROM operacional.access_review_execution_configuration GROUP BY origem_tipo')
            counts=dict(cursor.fetchall())
            require(set(counts)<= {'sql','legacy_copy','legacy_missing'} and
                    all(type(value) is int and value>=0 for value in counts.values()))
            details={'fontes_presentes':sum(value is not None for value in snapshot.payload.values()),
                     'snapshots_por_origem':counts}
    if require_selected:require(storage.enabled())
    return {**details,'modo':'conferencia_configuracoes_sql_somente_leitura','schema_sql':'presente',
            'postgresql_acessado':True,'autoridade_inicializada':True,'relatorio_sql_validado':True,
            'revisao':snapshot.revision,'conteudo_integral_confere_com_copia':True if source else None,
            'backend_selecionado':storage.enabled() if require_selected else None,
            'json_operacional_lido':False,'cofre_das_ferramentas_acessado':False}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True)
    for name in ('review','capture','apply','select','check-database'):mode.add_argument('--'+name,action='store_true')
    parser.add_argument('--source',type=Path)
    parser.add_argument('--reviewed-source',type=Path)
    parser.add_argument('--writers-stopped',action='store_true')
    parser.add_argument('--require-selected',action='store_true')
    args=parser.parse_args(argv)
    stage='validacao_contexto';attempted=False
    try:
        from scripts.database.postgresql_backup import runtime_guard
        runtime_guard()
        require(history_storage.enabled())
        repo=repository.AccessReviewConfigurationRepository()
        require(not args.require_selected or args.check_database)
        if args.capture or args.apply or args.select:
            require(args.writers_stopped and args.source is not None)
            require_stopped()
        stage=next(name for name in ('review','capture','apply','select','check_database') if getattr(args,name))
        if args.review or args.capture:
            require(args.reviewed_source is not None)
            bundle=review(args.reviewed_source,repo)
            if args.capture:
                core.freeze(private_source(args.source,'cutover'),bundle)
                require(source_equal(repo,args.source,bundle))
            report={**core.summary(bundle),'modo':'origem_configuracoes_conferida',
                    'ensaio_retido_conferido':True,'conteudo_configuracoes_confere_com_ensaio':True,
                    'json_operacional_lido':True}
        elif args.check_database:
            report=check_database(repo,source=args.source,require_selected=args.require_selected)
        else:
            bundle=load(args.source)
            require(source_equal(repo,args.source,bundle))
            def verify():
                require_stopped()
                return source_equal(repo,args.source,bundle)
            if args.apply:
                compatible_flags(absent=True)
                attempted=True
                core.apply(repo,bundle,verify_source=verify)
                require(verify())
                report={**check_database(repo,source=args.source),'modo':'carga_sql_configuracoes_confirmada',
                        'commit_executado':True,'json_operacional_lido':True}
            else:
                core.select(repo,bundle,verify_source=verify)
                report={'backend_configuracoes':'postgresql_exclusivo','fallback_json_permitido':False,
                        'json_operacional_lido':True}
        report.update(jobs_executados=False,automate_acionado=False,arquivos_origem_modificados=False,
                      nomes_ids_enderecos_contas_caminhos_e_segredos_exportados=False)
    except Exception as error:
        print(json.dumps({'modo':'ativacao_configuracoes_nao_confirmada','etapa':stage,
            'codigo':error.code if isinstance(error,repository.ConfigurationStoreError) else 'indisponivel',
            'carga_pode_ter_sido_tentada':attempted,
            'orientacao':'Preserve backup e flags. Confira SQL antes de repetir carga.'}))
        return 1
    print(json.dumps(report,indent=2,ensure_ascii=True))
    return 0


if __name__=='__main__':raise SystemExit(main())
