"""Exercise historical readers and atomic retention only in a fresh isolated clone."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile
import threading
from unittest.mock import patch
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))

from scripts.database import rehearse_access_review_configuration_consumers as consumers
from scripts.database import rehearse_access_review_configuration_history as historical
from services import access_review_configuration_storage as configurations
from services import access_review_history_storage as history
from services.access_review_history_session import AccessReviewSession
from services.access_review_v1 import settings
from services.access_review_v1.persistence import JobStore

require=consumers.require
TRACKED={'access_review_configuration_runtime':'id','access_review_execution_configuration':'execution_id',
         'access_review_jobs':'id','access_review_executions':'execution_id'}


def tracked(repo):
    result={}
    with repo.cursor() as cursor:
        for table,field in TRACKED.items():
            cursor.execute(f'SELECT {field},row_to_json(t) FROM operacional.{table} t ORDER BY {field}')
            result[table]=dict(cursor.fetchall())
    return result


def other_tables(repo):
    ignored=set(TRACKED)|{'access_review_history_runtime'}
    return [item for item in consumers.migration.fingerprint(repo)
            if not(item['schema']=='operacional' and item['table'] in ignored)]


def exercise(repo,root,session_factory,*,concurrent_repository,progress=None):
    progress={} if progress is None else progress
    progress['etapa']='carga_sintetica_historica'
    root=Path(root)
    original=consumers.synthetic()
    known,missing,recovered,monthly=uuid4(),uuid4(),uuid4(),uuid4()
    bundle={'version':1,'records':[
        {'execution_id':known.hex,'origin':'legacy_copy','payload':original},
        {'execution_id':missing.hex,'origin':'legacy_missing','payload':None}]}
    with repo.cursor(write=True) as cursor:historical.insert_records(cursor,bundle)
    before=repo.read()
    # Rehearsal must preserve the master; do not edit it. A read of the historic
    # payload while master already differs proves origin selection directly.
    require(before.payload!=original)
    with patch.object(configurations,'DATA_ROOT',root),patch.object(configurations,'enabled',return_value=True), \
            patch.object(configurations,'AccessReviewConfigurationRepository',return_value=repo), \
            patch.object(history,'enabled',return_value=True),patch.object(history,'connect',side_effect=session_factory):
        (root/'runtime/c'/known.hex/'config').mkdir(parents=True)
        progress['etapa']='leitura_retry_e_remontagem_historica'
        (root/'runtime/c'/known.hex/'config/auditorias.json').write_text('{"tentativas":9}')
        require(settings.load_settings(root/'runtime/c'/known.hex)['tentativas']==2)
        require(configurations.prepare(root,known).origin=='legacy_copy')
        require(configurations.prepare(root,recovered,source_identifier=known).revision is None)
        require(settings.load_settings(root/'runtime/g'/recovered.hex/'l')['tentativas']==2)
        for identifier,source in ((missing,None),(uuid4(),missing)):
            try:configurations.prepare(root,identifier,source_identifier=source)
            except consumers.repository.ConfigurationStoreError as error:
                require(error.code=='configuracao_historica_ausente')
            else:require(False)
        # Two real connections contend after reading the historical source.
        progress['etapa']='disputa_de_pin_historico'
        contender=uuid4();barrier=threading.Barrier(2)
        def pin(_):return concurrent_repository(barrier).execution(contender,pin=True,source_identifier=known)
        with ThreadPoolExecutor(max_workers=2) as pool:left,right=list(pool.map(pin,range(2)))
        require(left==right and left.origin=='legacy_copy' and left.revision is None)

        store=JobStore(root)
        progress['etapa']='historico_sintetico_e_vinculos'
        attribution={'trigger':'manual','requester':'synthetic'}
        job={'id':str(known),'status':'completed','created_at':1.0,'meta':{'attribution':attribution}}
        audit={'execucao_id':str(known),'status':'SUCESSO','data':'2026-01-01T00:00:00+00:00',
               'resumo':{'attribution':attribution}}
        store.save(job)
        with session_factory(root) as db:
            db.execute('INSERT INTO audit_execution VALUES (?, ?, ?, ?, ?)',
                (str(known),audit['data'],audit['status'],json.dumps(audit),audit['data']))
        # The restricted SQL function refuses snapshots still linked to history.
        progress['etapa']='recusa_de_exclusao_vinculada'
        try:
            with repo.cursor(write=True) as cursor:
                cursor.execute('SELECT operacional.purge_access_review_execution_configuration(%s)',(known.hex,))
        except consumers.repository.ConfigurationStoreError:pass
        else:require(False)
        require(repo.execution(known).payload==original)

        progress['etapa']='falha_de_arquivos'
        try:
            with history.cleanup_transaction(root,str(known),job,audit):raise PermissionError('Synthetic filesystem failure')
        except PermissionError:pass
        require(store.get(str(known))==job and repo.execution(known).payload==original)
        execute=AccessReviewSession.execute
        def fail_purge(db,query,parameters=()):
            if 'purge_access_review_execution_configuration' in query:raise history.AccessReviewHistoryError()
            return execute(db,query,parameters)
        with patch.object(AccessReviewSession,'execute',fail_purge):
            progress['etapa']='rollback_de_exclusoes_sql'
            try:
                with history.cleanup_transaction(root,str(known),job,audit):pass
            except history.AccessReviewHistoryError:pass
            else:require(False)
        require(store.get(str(known))==job and repo.execution(known).payload==original)
        with session_factory(root) as db:
            require(len(db.execute('SELECT payload_json FROM audit_execution WHERE execution_id IN (?,?)',
                                  (str(known),known.hex)).fetchall())==1)

        month={'id':str(monthly),'status':'completed','created_at':1.0,
               'meta':{'attribution':{'trigger':'monthly','requester':None}}}
        progress['etapa']='preservacao_mensal'
        store.save(month);configurations.prepare(root,monthly)
        try:
            with history.cleanup_transaction(root,str(monthly),month,None):require(False)
        except history.AccessReviewHistoryError:pass
        require(store.get(str(monthly))==month and repo.execution(monthly).origin=='sql')
        progress['etapa']='exclusao_atomica_completa'
        with history.cleanup_transaction(root,str(known),job,audit):pass
        require(store.get(str(known)) is None)
        try:repo.execution(known)
        except consumers.repository.ConfigurationStoreError as error:require(error.code=='nao_inicializado')
        else:require(False)
        with session_factory(root) as db:
            require(not db.execute('SELECT payload_json FROM audit_execution WHERE execution_id IN (?,?)',
                                   (str(known),known.hex)).fetchall())
        require(repo.execution(recovered).payload==original)
        # Collector has EXECUTE on the narrow function, no general DELETE.
        progress['etapa']='permissoes_collector'
        try:
            with repo.cursor(write=True) as cursor:
                cursor.execute('DELETE FROM operacional.access_review_execution_configuration WHERE execution_id=%s',
                               (recovered.hex,))
        except consumers.repository.ConfigurationStoreError:pass
        else:require(False)
        require(repo.execution(recovered).payload==original)
        require(repo.read()==before)
        require(not (root/'queue.sqlite3').exists() and not(root/'executions.sqlite3').exists())
    return {'copias_historicas_retry_e_remontagem_conferidos':True,
            'ausencia_historica_sem_configuracao_atual_conferida':True,
            'disputa_de_pin_historico_entre_conexoes_conferida':True,
            'falha_de_arquivos_preserva_historico_e_configuracao':True,
            'falha_de_limpeza_reverte_exclusoes_sql':True,
            'historico_e_snapshot_excluidos_na_mesma_transacao':True,
            'mensal_preservada':True,'remontagem_preservada_apos_limpeza_da_origem':True,
            'funcao_recusa_historico_ainda_vinculado':True,'collector_sem_delete_direto':True,
            'cadastro_principal_preservado':True,'sqlite_nao_criado':True}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',required=True)
    args=parser.parse_args(argv)
    progress={'etapa':'validacao_contexto'}
    try:
        from scripts.database.postgresql_backup import runtime_guard
        runtime_guard()
        repo=consumers.committed_repository(args.database)
        progress['etapa']='checkpoint_inicial'
        before=tracked(repo);others=other_tables(repo)
        def session(root):
            # Native raw psycopg connection, shared history advisory fence.
            return AccessReviewSession(connection_factory=repo.factory,identity_validator=repo.identity)
        with tempfile.TemporaryDirectory(prefix='.configuration-provenance-',dir=ROOT/'instance') as folder:
            require(Path(folder).resolve().is_relative_to((ROOT/'instance').resolve()))
            result=exercise(repo,Path(folder).resolve(),session,
                concurrent_repository=lambda barrier:consumers.committed_repository(args.database,pin_barrier=barrier),
                progress=progress)
        progress['etapa']='preservacao_das_linhas_anteriores'
        after=tracked(repo)
        require(all(all(after[table].get(identifier)==value for identifier,value in rows.items())
                    for table,rows in before.items()))
        require(other_tables(repo)==others)
        result.update(modo='ensaio_proveniencia_e_retencao_configuracoes_sql_isolado',banco_isolado=args.database,
            linhas_anteriores_preservadas=True,outras_tabelas_preservadas=True,tabelas_conferidas=len(others),
            dados_sinteticos_confirmados_somente_no_isolado=True,backend_producao_alterado=False,
            jobs_reais_executados=False,pad_real_executado=False,automate_acionado=False,
            documentos_e_cofre_das_ferramentas_producao_acessados=False,banco_isolado_mantido=True,
            nomes_ids_enderecos_contas_caminhos_e_segredos_exportados=False)
    except Exception as error:
        print(json.dumps({'modo':'ensaio_proveniencia_configuracoes_nao_confirmado',
            'etapa':progress['etapa'],
            'codigo':error.code if isinstance(error,(consumers.repository.ConfigurationStoreError,
                                                    history.AccessReviewHistoryError)) else 'indisponivel',
            'backend_producao_alterado':False,'orientacao':'Preserve a copia isolada. Nao repetir automaticamente.'}))
        return 1
    print(json.dumps(result,indent=2,ensure_ascii=True))
    return 0


if __name__=='__main__':raise SystemExit(main())
