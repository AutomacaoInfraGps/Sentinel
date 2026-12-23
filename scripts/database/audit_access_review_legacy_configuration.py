"""Count historical configuration copies without reading documents or starting jobs."""

from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from uuid import UUID

ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))

from scripts.database import simulate_access_review_configuration as simulation
from services import access_review_configuration_repository as repository
from services import access_review_configuration_storage as storage

MAX_RECORDS=10000
AREAS=(('w','windows'),('l','linux'),('a','admanager'),('f','firewalls'))


def require(value):
    if not value:raise repository.ConfigurationStoreError('dados_invalidos')


def read_history():
    from services.operational_postgres import connect_collector, _identity
    with connect_collector(read_only=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            cursor.execute("SET LOCAL statement_timeout='10s'")
            _identity(cursor)
            cursor.execute("SELECT to_regclass('operacional.access_review_jobs') IS NOT NULL,"
                           "to_regclass('operacional.access_review_executions') IS NOT NULL,"
                           "to_regclass('operacional.access_review_configuration_runtime') IS NOT NULL,"
                           "to_regclass('operacional.access_review_execution_configuration') IS NOT NULL")
            present=cursor.fetchone()
            require(present is not None and present[:2]==(True,True))
            cursor.execute("SELECT id,state,payload::jsonb->'meta'->'collection_home' "
                           f'FROM operacional.access_review_jobs ORDER BY id LIMIT {MAX_RECORDS+1}')
            jobs=cursor.fetchall()
            cursor.execute(f'SELECT execution_id FROM operacional.access_review_executions '
                           f'ORDER BY execution_id LIMIT {MAX_RECORDS+1}')
            executions=[row[0] for row in cursor.fetchall()]
            require(len(jobs)<=MAX_RECORDS and len(executions)<=MAX_RECORDS)
    return jobs,executions,{'schema_configuracao_principal_presente':bool(present[2]),
                            'schema_configuracao_execucao_presente':bool(present[3])}


def candidate(root,path):
    root,path=Path(root).absolute(),Path(path).absolute()
    require(path.is_relative_to(root) and path!=root and not any(part in ('.','..') for part in path.relative_to(root).parts))
    for name in repository.SOURCES:
        storage._guard_path(path/'config'/f'{name}.json')
    before=simulation.capture(path)
    if not any(raw is not None for raw in before.values()):
        return 'ausente',None
    payload={name:None if raw is None else json.loads(raw.decode('utf-8-sig'),
             object_pairs_hook=simulation.source.unique,parse_constant=simulation.source.reject_constant)
             for name,raw in before.items()}
    require(not any(raw is not None and payload[name] is None for name,raw in before.items()))
    prepared=repository.validate(payload)
    for name in repository.SOURCES:
        storage._guard_path(path/'config'/f'{name}.json')
    if before!=simulation.capture(path):return 'alterada',None
    return 'confirmada',prepared


def inspect(root,jobs,executions):
    root=Path(root).absolute()
    identifiers={}
    invalid=Counter(); states=Counter(); pointers={}
    for identifier,state,pointer in jobs:
        states[state if state in ('queued','running','completed','failed') else 'outro']+=1
        try:key=UUID(str(identifier)).hex
        except (ValueError,TypeError,AttributeError):invalid['ids_jobs_nao_uuid']+=1;continue
        identifiers[key]=identifiers.get(key,0)+1
        if pointer is not None:pointers.setdefault(key,[]).append(pointer)
    for identifier in executions:
        try:key=UUID(str(identifier)).hex
        except (ValueError,TypeError,AttributeError):invalid['ids_execucoes_nao_uuid']+=1;continue
        identifiers.setdefault(key,0)
    totals=Counter(); kinds={'coleta':Counter(),'recuperacao':Counter()}; sources=Counter()
    for identifier in identifiers:
        paths={root/'runtime/c'/identifier:'coleta'}
        for pointer in pointers.get(identifier,[]):
            try:
                require(isinstance(pointer,str) and bool(pointer) and not any(ord(c)<32 for c in pointer))
                relative=Path(pointer)
                require(not relative.is_absolute() and not relative.drive and
                        not any(part in ('.','..') or ':' in part for part in relative.parts))
                require(any(part in (identifier,str(UUID(identifier))) for part in relative.parts))
                target=root/relative
                require(target.is_relative_to(root))
                paths[target]='coleta'
            except repository.ConfigurationStoreError:
                totals['ponteiros_nao_examinados']+=1
        for short,long in AREAS:
            for suffix in ('h','home'):
                paths[root/'runtime/e'/identifier/short/suffix]='recuperacao'
                paths[root/'dados/recuperacao'/str(UUID(identifier))/long/suffix]='recuperacao'
        seen=set()
        for path,kind in paths.items():
            try:
                status,payload=candidate(root,path)
            except (OSError,ValueError,TypeError,RecursionError,repository.ConfigurationStoreError):
                status,payload='nao_confirmada',None
            kinds[kind][status]+=1
            if payload is not None:
                seen.add(kind)
                totals['origens_com_configuracao_confirmada']+=1
                for name,value in payload.items():
                    if value is not None:sources[name]+=1
        if 'coleta' in seen:totals['execucoes_com_configuracao_da_coleta']+=1
        if 'recuperacao' in seen:totals['execucoes_com_configuracao_de_recuperacao']+=1
        if not seen:totals['execucoes_sem_configuracao_identificada']+=1
    return {'jobs_sql':len(jobs),'execucoes_sql':len(executions),'ids_uuid_distintos':len(identifiers),
            'ids_com_mais_de_um_job':sum(count>1 for count in identifiers.values()),'ids_invalidos':dict(invalid),
            'estados_jobs':dict(states),'jobs_ativos_observados':states['queued']+states['running'],
            'configuracoes_anteriores':dict(totals),
            'origens_por_situacao':{kind:dict(counts) for kind,counts in kinds.items()},
            'fontes_presentes_nas_copias':{name:sources[name] for name in repository.SOURCES},
            'comparacao_integral_entre_origens_nao_realizada':True,
            'ausencia_de_copia_nao_autoriza_usar_configuracao_atual':True,
            'documentos_modelos_manifests_evidencias_e_credenciais_nao_lidos':True}


def main():
    try:
        from scripts.database.postgresql_backup import runtime_guard
        runtime_guard()
        selected=storage.enabled()
        jobs,executions,schemas=read_history()
        report={'modo':'levantamento_configuracoes_anteriores_revisao_acessos_somente_leitura',
                'auditado_em_utc':datetime.now(timezone.utc).isoformat(),
                'levantamento_concluido':True,'selecao_configuracao_sql_no_console':selected,
                **schemas,**inspect(storage.DATA_ROOT,jobs,executions),
                'postgresql_acessado':True,'credencial_sql_existente_utilizada':True,
                'cofre_das_ferramentas_acessado':False,'aplicativo_importado':False,
                'jobs_executados':False,'automate_acionado':False,'arquivos_modificados':False,
                'backend_alterado':False,'snapshot_atomico_entre_arquivos_e_sql':False,
                'ausencia_de_jobs_ativos_nao_comprova_fronteira_segura':True,
                'nomes_ids_enderecos_contas_caminhos_e_segredos_exportados':False}
    except Exception as error:
        print(json.dumps({'modo':'levantamento_configuracoes_anteriores_nao_confirmado',
            'codigo':error.code if isinstance(error,repository.ConfigurationStoreError) else 'indisponivel',
            'arquivos_modificados':False,'backend_alterado':False}))
        return 1
    print(json.dumps(report,indent=2,ensure_ascii=True))
    return 0


if __name__=='__main__':raise SystemExit(main())
