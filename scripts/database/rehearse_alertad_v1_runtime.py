"""End-to-end synthetic worker and web consumers; isolated DB only."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import datetime,timezone
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts.database.rehearse_alertad_v1 import require
from scripts.database.rehearse_alertad_v1_core import seed
from services.alertad_v1_sql_core import IsolatedV1Core,CoreError
from services.alertad_v1_sql_worker import IsolatedWorkerStore,refresh,LOCK_NAMESPACE,LOCK_RESOURCE
from services.alertad_v1_sql_reader import IsolatedV1Reader
from services.alertad_v1.src.alertad import cli,manual_refresh
from services.alertad_v1.src.alertad.contracts import (
    CollectedEvent,EventBatch,EventCheckpoint,CheckpointAdvance,DeliveryResult,
    DirectoryResolution,DirectoryResolutionStatus,DirectoryObject)
from services.alertad_v1.src.alertad.parsing import parse_windows_event
from services.alertad_v1.src.alertad.config import RetentionPolicy
from services.alertad_v1.src.alertad.rules import GroupMatcher
from services.alertad_v1.src.alertad.worker import AlertWorker,WorkerAlreadyRunningError
from services import alertad_monitoring,alertad_notifications,alertad_v2_bridge

DATABASE=re.compile(r'sentinel_alertad_v1_runtime_[0-9]{8}_[0-9]{6}_[0-9]{3}')


class Source:
    def __init__(self,source,xml):
        self.source,self.xml=source,xml
        self.checkpoint=EventCheckpoint(source,'synthetic-bookmark','synthetic-generation',1)
    def read_new_events(self,checkpoint,*,limit):
        if checkpoint is not None: return EventBatch((),None,False)
        return EventBatch((CollectedEvent(self.xml,self.checkpoint),),self.checkpoint,False)
    def checkpoint_at_end(self): return self.checkpoint


class Resolver:
    def resolve_sid(self,sid):
        return DirectoryResolution(DirectoryResolutionStatus.RESOLVED,
            DirectoryObject(sid,'synthetic.account','user','SYNTHETIC'))


def exercise(database,factory,probe):
    require(DATABASE.fullmatch(database) is not None)
    seed(database,factory)
    raw=IsolatedV1Core(database,connection_factory=factory)
    store=IsolatedWorkerStore(database,connection_factory=factory)
    xml=(ROOT/'services/alertad_v1/tests/fixtures/event_4732.xml').read_text(encoding='utf-8')
    event=parse_windows_event(xml)
    calls=[]
    class Notifier:
        def send(self,item,message):
            require(message and item.event_id==event.event_id)
            store.assert_worker_lock()
            require(not probe())
            calls.append(item.event_id)
            return DeliveryResult(True)
    settings=SimpleNamespace(validate_for_worker=lambda:None,max_delivery_attempts=6,
        event_log_channel='synthetic-cli',event_overlap_size=1,delivery_channels=('email',),
        fixed_groups=frozenset({event.target_user_name}),group_name_prefix='NO_MATCH_',
        event_batch_size=10,poll_interval_seconds=0.05,retention=RetentionPolicy())
    args=SimpleNamespace(password_expiry_deliveries=False,password_expiry=False,account_scope=None,
        env_file=None,sentinel_environment=None,settings=Path('not-read.json'),log_file=Path('not-written.log'),
        database=Path('not-read.db'),dry_run=False,initialize_at_end=False,once=True)
    with patch.object(cli.Settings,'load',return_value=settings), \
            patch.object(cli,'configure_logging'),patch.object(cli,'_directory_resolver',return_value=Resolver()), \
            patch.object(cli,'_notifiers',return_value={'email':Notifier()}), \
            patch.object(cli,'WindowsEventLogSource',side_effect=lambda channel,*a,**k:Source(channel,xml)), \
            redirect_stdout(io.StringIO()):
        require(cli._run_worker(args,store_factory=lambda *a,**k:store)==0)
    require(len(calls)==1 and raw.event_count()==1 and raw.status_counts()['sent']==1)
    require(probe())

    # Exercise the continuous entry: the lock survives stop until a finite send finishes.
    started,finish,stop=threading.Event(),threading.Event(),threading.Event()
    errors=[]
    loop_store=IsolatedWorkerStore(database,connection_factory=factory)
    second_xml=re.sub(r'<EventRecordID>[^<]+</EventRecordID>',
        '<EventRecordID>'+str(event.event_record_id+100)+'</EventRecordID>',xml,count=1)
    require(parse_windows_event(second_xml).event_key!=event.event_key)
    class BlockingNotifier:
        def send(self,item,message):
            started.set()
            require(finish.wait(10))
            loop_store.assert_worker_lock()
            return DeliveryResult(True)
    worker=AlertWorker(source=Source('synthetic-loop',second_xml),store=loop_store,resolver=Resolver(),
        matcher=GroupMatcher((event.target_user_name,),'NO_MATCH_'),channels=('email',),
        notifiers={'email':BlockingNotifier()},poll_interval_seconds=0.05)
    def run():
        try: worker.run(stop)
        except BaseException as error: errors.append(type(error).__name__)
    thread=threading.Thread(target=run,daemon=False)
    thread.start()
    try:
        require(started.wait(10))
        stop.set()
        require(thread.is_alive() and not probe())
    finally:
        stop.set(); finish.set(); thread.join(15)
    require(not thread.is_alive() and not errors and probe())
    require(raw.event_count()==2 and raw.status_counts()['sent']==2)

    # A closed owner session poisons its store. Releasing it cannot clear a new owner.
    old=IsolatedWorkerStore(database,connection_factory=factory)
    new=IsolatedWorkerStore(database,connection_factory=factory)
    with old.worker_lock() as lost:
        lost.db.close()
        with new.worker_lock():
            try: old.advance_checkpoint(CheckpointAdvance(None,EventCheckpoint('synthetic-lost','position','generation',1)))
            except CoreError as error: require(error.code=='worker_lock_perdido')
            else: require(False)
            lost.release()
            new.assert_worker_lock()
    # Also prove fencing with an old connection still open after losing its lock.
    stale_store=IsolatedWorkerStore(database,connection_factory=factory)
    current_store=IsolatedWorkerStore(database,connection_factory=factory)
    with stale_store.worker_lock() as stale:
        with stale.db.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_unlock(%s::integer,%s::integer)',(LOCK_NAMESPACE,LOCK_RESOURCE))
            require(cursor.fetchone()==(True,))
        stale.db.commit()
        with current_store.worker_lock():
            try: stale_store.get_checkpoint('synthetic-cli')
            except CoreError as error: require(error.code=='worker_lock_perdido')
            else: require(False)
            stale.release()
            current_store.assert_worker_lock()

    config={'alertad':{'enabled':True,'sqlite_path':str(ROOT/'instance/not-read-synthetic.db')}}
    def reader_factory(path): return IsolatedV1Reader(raw)
    view=alertad_monitoring.monitor_data(config,authorized=True,reader_factory=reader_factory,environ={})
    require(view['enabled'] and len(view['alerts'])==2)
    notices=alertad_notifications.load_alertad_notifications(config,authorized=True,reader_factory=reader_factory,environ={})
    require(len(notices)==2)
    with patch.object(alertad_v2_bridge,'settings',return_value=Path('not-read-v2')), \
            patch.object(alertad_v2_bridge,'notifications',return_value=[]):
        require(len(alertad_notifications.load_alertad_notifications(config,authorized=True,reader_factory=reader_factory,environ={}))==2)
    try: alertad_monitoring.monitor_data(config,authorized=False,reader_factory=lambda p:require(False),environ={})
    except PermissionError: pass
    else: require(False)
    require(alertad_notifications.load_alertad_notifications(config,authorized=False,reader_factory=lambda p:require(False),environ={})==[])
    try: alertad_monitoring.manual_refresh_data(config,authorized=False,environ={},refresh_backend=lambda *a,**k:require(False))
    except PermissionError: pass
    else: require(False)

    now=datetime.now(timezone.utc)
    with new.worker_lock():
        require(manual_refresh.claim_refresh(new,now) is None)
    callback=lambda path,**kwargs:refresh(raw,**kwargs)
    def request(index):
        return alertad_monitoring.manual_refresh_data(config,authorized=True,now=now,refresh_backend=callback,environ={})
    with ThreadPoolExecutor(max_workers=2) as pool:
        requests=list(pool.map(request,range(2)))
    require(requests[0]['id']==requests[1]['id'])
    with new.worker_lock():
        claimed=manual_refresh.claim_refresh(new,now)
        require(claimed is not None)
        manual_refresh.finish_refresh(new,claimed,now,checked=1,failed=0)
    result=alertad_monitoring.manual_refresh_data(config,authorized=True,request_id=claimed['id'],now=now,refresh_backend=callback,environ={})
    require(result['status']=='done' and result['checked']==1)
    before=raw.status_counts()['sent']
    require(before==2)
    return {'cli_once_com_store_sql_conferido':True,'worker_continuo_e_shutdown_conferidos':True,
        'outro_processo_bloqueado_ate_fim_da_entrega_simulada':True,
        'perda_de_sessao_impede_worker_antigo':True,'liberacao_antiga_nao_remove_novo_dono':True,
        'geracao_nova_rejeita_conexao_antiga_ainda_aberta':True,
        'monitor_sino_e_feed_de_grupos_com_v2_conferidos':True,
        'nao_operador_sem_consulta_ou_exposicao':True,'refresh_manual_concorrente_reutiliza_pedido':True,
        'worker_conclui_refresh_sem_envio_extra':True}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',required=True)
    parser.add_argument('--probe-lock',action='store_true')
    args=parser.parse_args(argv)
    try:
        require(DATABASE.fullmatch(args.database) is not None)
        from scripts.database.postgresql_backup import runtime_guard
        from services.operational_postgres_credentials import read_collector_password
        import psycopg
        runtime_guard()
        password=read_collector_password()
        def factory(*,read_only):
            return psycopg.connect(host='127.0.0.1',port=5433,dbname=args.database,
                user='sentinel_collector',password=password,autocommit=False,connect_timeout=5,
                options='-c search_path=pg_catalog -c timezone=UTC')
        if args.probe_lock:
            store=IsolatedWorkerStore(args.database,connection_factory=factory)
            try:
                with store.worker_lock(): pass
                acquired=True
            except WorkerAlreadyRunningError: acquired=False
            print(json.dumps({'lock_acquired':acquired}))
            return 0
        def probe():
            result=subprocess.run([sys.executable,'-B','-X','utf8',str(Path(__file__).resolve()),
                '--database',args.database,'--probe-lock'],capture_output=True,text=True,timeout=20)
            require(result.returncode==0)
            body=json.loads(result.stdout)
            require(set(body)=={'lock_acquired'} and type(body['lock_acquired']) is bool)
            return body['lock_acquired']
        report=exercise(args.database,factory,probe)
    except Exception as error:
        print(json.dumps({'modo':'ensaio_runtime_alertad_v1_nao_confirmado','etapa':'worker_e_web_sql_isolado',
            'codigo':error.code if isinstance(error,CoreError) else 'dados_ou_sql_nao_confirmados',
            'backend_alterado':False,'workers_producao_alterados':False,
            'orientacao':'Preserve o novo isolado; nao repetir automaticamente.'}))
        return 1
    report.update(modo='ensaio_worker_web_alertad_v1_sql_isolado',banco_isolado=args.database,
        dados_sinteticos_confirmados_somente_no_isolado=True,backend_alterado=False,
        workers_producao_alterados=False,ad_real_consultado=False,envios_reais_executados=False,
        v2_producao_acessado=False,selecao_e_ativacao_ainda_pendentes=True,
        contas_bookmarks_tokens_e_segredos_exportados=False)
    print(json.dumps(report,indent=2))
    return 0


if __name__=='__main__': raise SystemExit(main())
