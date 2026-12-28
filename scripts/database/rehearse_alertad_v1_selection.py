"""Prove persisted selection/entry point against the final DDL, only in a new isolate."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts.database import alertad_v1_cutover as cutover
from scripts.database.rehearse_alertad_v1 import require
from scripts.database.rehearse_alertad_v1_runtime import Source, Resolver
from scripts import run_alertad_v1_sql as launcher
from services import alertad_v1_storage as storage, alertad_monitoring, alertad_notifications, alertad_v2_bridge
from services.alertad_v1_schema import COLUMNS
from services.alertad_v1.src.alertad import cli
from services.alertad_v1.src.alertad.config import RetentionPolicy
from services.alertad_v1.src.alertad.contracts import DeliveryResult
from services.alertad_v1.src.alertad.parsing import parse_windows_event

DATABASE=re.compile(r'sentinel_alertad_v1_selection_[0-9]{8}_[0-9]{6}_[0-9]{3}')


def bundle():
    tables={table:[] for table in COLUMNS}
    tables['runtime_metadata']=[[42,'database_mode','production']]
    tables['collection_checkpoints']=[[19,'synthetic-preserved','opaque-bookmark-preserved',
        '2026-01-01T00:00:00+00:00','synthetic-original-generation',7]]
    return {'schema':7,'tables':tables,'occurrence_highwater':57}


def exercise(database,factory):
    require(DATABASE.fullmatch(database) is not None and storage.selection() is None)
    with tempfile.TemporaryDirectory(prefix='sentinel-alertad-selection-') as folder:
        root=Path(folder)
        source=root/'legacy-source-do-not-create.db'
        config,required=root/'storage.json',root/'required.json'
        expected=bundle()
        db=factory(read_only=False)
        try:
            with db.cursor() as cursor:
                cursor.execute('SELECT current_database(),current_user,inet_server_port()')
                require(cursor.fetchone()==(database,'sentinel_collector',5433))
                cutover.load(cursor,expected,source)
            db.commit()
            with db.cursor() as cursor: cutover.checked(cursor,expected,source)
            db.rollback()
        finally: db.close()
        with patch.object(storage,'CONFIG_PATH',config),patch.object(storage,'REQUIRED_PATH',required), \
             patch.object(storage,'DATABASE',database),patch.object(storage,'_connect',factory):
            required.write_text('{"version":1}',encoding='utf-8')
            try: storage.selection()
            except storage.CoreError: pass
            else: require(False)
            config.write_text(json.dumps({'backend':'postgresql','origin':str(source)}),encoding='utf-8')
            raw=storage.store(source)
            previous=raw.get_checkpoint('synthetic-preserved')
            require(previous.value=='opaque-bookmark-preserved' and previous.sequence==7)
            with redirect_stdout(io.StringIO()):
                require(launcher.main(['status',str(source)])==0)
                require(launcher.main(['worker',str(source),'--settings','not-read','--initialize-at-end'])==2)
            xml=(ROOT/'services/alertad_v1/tests/fixtures/event_4732.xml').read_text(encoding='utf-8')
            event=parse_windows_event(xml)
            calls=[]
            class Notifier:
                def send(self,item,message):
                    calls.append(item.event_id)
                    return DeliveryResult(True)
            settings=SimpleNamespace(validate_for_worker=lambda:None,max_delivery_attempts=6,
                event_log_channel='selection-synthetic',event_overlap_size=1,delivery_channels=('email',),
                fixed_groups=frozenset({event.target_user_name}),group_name_prefix='NO_MATCH_',
                event_batch_size=10,poll_interval_seconds=0.05,retention=RetentionPolicy())
            with patch.object(cli.Settings,'load',return_value=settings),patch.object(cli,'configure_logging'), \
                 patch.object(cli,'_directory_resolver',return_value=Resolver()), \
                 patch.object(cli,'_notifiers',return_value={'email':Notifier()}), \
                 patch.object(cli,'WindowsEventLogSource',side_effect=lambda channel,**kw:Source(channel,xml)), \
                 redirect_stdout(io.StringIO()):
                args=['worker',str(source),'--settings','not-read.json','--once']
                require(launcher.main(args)==0 and launcher.main(args)==0)
            require(len(calls)==1 and raw.status_counts()['sent']==1)
            require(raw.get_checkpoint('synthetic-preserved')==previous)
            view_config={'alertad':{'enabled':True,'sqlite_path':str(source)}}
            require(len(alertad_monitoring.monitor_data(view_config,authorized=True,environ={})['alerts'])==1)
            require(len(alertad_notifications.load_alertad_notifications(view_config,authorized=True,environ={}))==1)
            with patch.object(alertad_v2_bridge,'settings',return_value=Path('not-read-v2')), \
                 patch.object(alertad_v2_bridge,'notifications',return_value=[]):
                require(len(alertad_notifications.load_alertad_notifications(view_config,authorized=True,environ={}))==1)
            # SQL unavailable: no source file is opened/created as a fallback.
            with patch.object(storage,'_connect',side_effect=ConnectionError('synthetic')):
                try: alertad_monitoring.monitor_data(view_config,authorized=True,environ={})
                except ConnectionError: pass
                else: require(False)
                require(alertad_notifications.load_alertad_notifications(view_config,authorized=True,environ={})==[])
            require(not source.exists())
        require(storage.selection() is None)
    return {'carga_atomica_e_comparacao_integral_conferidas':True,
        'contador_iniciado_apos_maior_ordem_original':True,'checkpoint_original_preservado':True,
        'selecao_temporaria_incompleta_recusada':True,'launcher_sql_e_reinicio_sem_reenvio_conferidos':True,
        'web_e_sino_usam_selecao_sem_injecao_de_leitor':True,'feed_v1_com_v2_preservado':True,
        'sql_indisponivel_sem_fallback_ou_criacao_sqlite':True,'reset_de_checkpoint_recusado':True}


def main(argv=None):
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',required=True)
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
                options='-c search_path=pg_catalog -c timezone=UTC'+
                        (' -c default_transaction_read_only=on' if read_only else ''))
        result=exercise(args.database,factory)
        result.update(modo='ensaio_selecao_e_carga_final_alertad_v1_sql_isolado',banco_isolado=args.database,
            schema_final_aplicado_somente_no_isolado=True,marcadores_producao_alterados=False,
            dados_sinteticos_confirmados_somente_no_isolado=True,backend_producao_alterado=False,
            tarefas_e_workers_producao_alterados=False,ad_real_consultado=False,envios_reais_executados=False,
            v2_producao_acessado=False,contas_bookmarks_tokens_e_segredos_exportados=False)
        print(json.dumps(result,indent=2))
        return 0
    except Exception:
        print(json.dumps({'modo':'ensaio_selecao_alertad_v1_nao_confirmado',
            'etapa':'selecao_e_carga_sql_isoladas','backend_producao_alterado':False,
            'orientacao':'Preserve o novo isolado; envie o retorno, sem repetir automaticamente.'}))
        return 1


if __name__=='__main__': raise SystemExit(main())
