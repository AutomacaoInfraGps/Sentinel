"""Atomic configuration cutover primitives; importing this module changes nothing."""

from copy import deepcopy
import json
import os
from pathlib import Path
from uuid import UUID

from scripts.database import audit_access_review_legacy_configuration as audit
from scripts.database import rehearse_access_review_configuration_history as historical
from scripts.database import simulate_access_review_configuration as simulation
from services import access_review_configuration_repository as repository
from services import access_review_configuration_storage as storage
from services.access_review_history_repository import LOCK


def require(value):
    if not value:raise repository.ConfigurationStoreError('conflito')


def metadata(cursor):
    cursor.execute('SELECT revisao FROM operacional.access_review_history_runtime WHERE id=1 AND version=1')
    row=cursor.fetchone()
    require(row is not None and type(row[0]) is int and row[0]>0)
    revision=row[0]
    cursor.execute("SELECT id,state,payload::jsonb->'meta'->'collection_home' FROM operacional.access_review_jobs "
                   f'ORDER BY id LIMIT {audit.MAX_RECORDS+1}')
    jobs=[list(row) for row in cursor.fetchall()]
    cursor.execute(f'SELECT execution_id FROM operacional.access_review_executions ORDER BY execution_id LIMIT {audit.MAX_RECORDS+1}')
    executions=[row[0] for row in cursor.fetchall()]
    return validate_metadata({'revision':revision,'jobs':jobs,'executions':executions})


def validate_metadata(value):
    require(isinstance(value,dict) and set(value)=={'revision','jobs','executions'})
    require(type(value['revision']) is int and value['revision']>0)
    require(isinstance(value['jobs'],list) and len(value['jobs'])<=audit.MAX_RECORDS and
            isinstance(value['executions'],list) and len(value['executions'])<=audit.MAX_RECORDS)
    seen=set()
    for job in value['jobs']:
        require(isinstance(job,list) and len(job)==3 and job[1] in ('completed','failed'))
        require(isinstance(job[0],str) and (job[2] is None or isinstance(job[2],str)))
        identity=UUID(job[0]).hex
        require(identity not in seen);seen.add(identity)
    require(all(isinstance(identity,str) for identity in value['executions']))
    require(len({UUID(identity).hex for identity in value['executions']})==len(value['executions']))
    return deepcopy(value)


def validate(bundle):
    require(isinstance(bundle,dict) and set(bundle)=={'version','master','history','metadata'} and
            type(bundle['version']) is int and bundle['version']==1)
    repository.validate(bundle['master'])
    historical.validate(bundle['history'])
    source=validate_metadata(bundle['metadata'])
    identities={UUID(row[0]).hex for row in source['jobs']}|{UUID(identity).hex for identity in source['executions']}
    require(identities=={row['execution_id'] for row in bundle['history']['records']})
    require(len(json.dumps(bundle,ensure_ascii=True,allow_nan=False).encode())<=historical.MAX_BYTES)
    return deepcopy(bundle)


def live_bundle(repo,*,root=storage.DATA_ROOT,require_legacy=True):
    require(type(require_legacy) is bool)
    if require_legacy:require(not storage.enabled())
    with repo.cursor() as cursor:before=metadata(cursor)
    master=simulation.read_sources(root)
    old=historical.collect(root,before['jobs'],before['executions'])
    with repo.cursor() as cursor:after=metadata(cursor)
    require(before==after and simulation.read_sources(root)==master and
            historical.collect(root,after['jobs'],after['executions'])==old)
    return validate({'version':1,'master':master,'history':old,'metadata':before})


def read_bundle(path):
    raw=historical.migration.private_source.source.read_file(Path(path).parent,Path(path))
    require(len(raw)<=historical.MAX_BYTES)
    return validate(json.loads(raw.decode('utf-8'),object_pairs_hook=simulation.source.unique,
                              parse_constant=simulation.source.reject_constant))


def freeze(path,bundle):
    bundle=validate(bundle)
    with Path(path).open('xb') as stream:
        stream.write(json.dumps(bundle,ensure_ascii=True,allow_nan=False).encode())
        stream.flush();os.fsync(stream.fileno())
    require(read_bundle(path)==bundle)


def checked(cursor,bundle):
    bundle=validate(bundle)
    cursor.execute(repository.READ_SQL)
    master=repository._decode(cursor.fetchone())
    require(master.revision==1 and master.payload==bundle['master'])
    cursor.execute(historical.READ_SQL)
    expected=sorted((row['execution_id'],1,row['origin'],None,row['payload'])
                    for row in bundle['history']['records'])
    require(cursor.fetchall()==expected)
    require(metadata(cursor)==bundle['metadata'])
    return master


def apply(repo,bundle,*,verify_source):
    require(callable(verify_source))
    bundle=validate(bundle)
    with repo.cursor(write=True) as cursor:
        cursor.execute("SET LOCAL statement_timeout='30s'")
        cursor.execute('SELECT pg_advisory_xact_lock(%s,%s)',LOCK)
        require(metadata(cursor)==bundle['metadata'])
        for table in ('access_review_configuration_runtime','access_review_execution_configuration'):
            cursor.execute(f'SELECT count(*) FROM operacional.{table}')
            require(cursor.fetchone()==(0,))
        cursor.execute('INSERT INTO operacional.access_review_configuration_runtime(id,version,estado) '
                       'VALUES (1,1,%s::jsonb) RETURNING version,revisao,estado',
                       (json.dumps(bundle['master'],ensure_ascii=True,allow_nan=False),))
        saved=repository._decode(cursor.fetchone())
        require(saved.revision==1 and saved.payload==bundle['master'])
        historical.insert_records(cursor,bundle['history'])
        checked(cursor,bundle)
        require(verify_source() is True)
    with repo.cursor() as cursor:checked(cursor,bundle)


def summary(bundle):
    bundle=validate(bundle)
    return {'fontes_presentes':sum(value is not None for value in bundle['master'].values()),
            **historical.summary(bundle['history']),
            'jobs_encerrados':len(bundle['metadata']['jobs']),
            'execucoes_no_historico':len(bundle['metadata']['executions']),
            'revisao_historico_conferida':bundle['metadata']['revision'],
            'nomes_ids_enderecos_contas_caminhos_e_segredos_exportados':False}


def select(repo,bundle,*,verify_source):
    with repo.cursor() as cursor:checked(cursor,bundle)
    require(verify_source() is True)
    flags=((storage.REQUIRED_PATH,b'{"version":1}'),(storage.CONFIG_PATH,b'{"backend":"postgresql"}'))
    for path,raw in flags:
        storage._guard_path(path)
        if os.path.lexists(path):
            require(path.is_file() and path.stat().st_size==len(raw) and path.read_bytes()==raw)
    # Guard first: interruption between flags must fail closed, not read JSON.
    for path,raw in flags:
        if not os.path.lexists(path):
            with path.open('xb') as stream:
                stream.write(raw);stream.flush();os.fsync(stream.fileno())
    require(storage.enabled())
