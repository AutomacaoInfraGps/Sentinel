"""Synthetic COPY transport/rollback proof in a new V2 isolate; no live payloads."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts.database import alertad_v2_model as model
from services.alertad_v2_schema import STORES


def fixtures(root):
    from services.alertad_v2.src.alertad_v2.journal import SqliteCaptureJournal
    from services.alertad_v2.src.alertad_v2.integrated import IntegratedEffects
    from services.alertad_v2.src.alertad_v2.directory_tasks import IntegratedDirectoryTasks
    from services.alertad_v2.src.alertad_v2.mailbox import CommandMailbox
    for kind,factory,kwargs in (('capture',SqliteCaptureJournal,{}),('effects',IntegratedEffects,{}),
            ('directory',IntegratedDirectoryTasks,{}),('commands',CommandMailbox,{'create':True})):
        with factory(Path(root)/STORES[kind]['filename'],**kwargs) as store:
            db=store._connection
            with store._transaction():
                for name,table in STORES[kind]['tables'].items():
                    if name=='queue_counters':
                        db.execute("UPDATE queue_counters SET pending=1 WHERE lane='recent'"); continue
                    values=[]
                    for field,kind_name,nonnull,default,pk in table['columns']:
                        if not nonnull and not pk: value=None
                        elif kind_name=='INTEGER': value=0 if field in ('done','locked') else 1
                        elif field=='lane': value='recent'
                        elif field=='channel': value='internal' if name=='outbox' else 'teams'
                        elif field=='status': value='pending'
                        elif field.endswith('_json') or field=='targets': value='{"synthetic":"\\n\\t雪\\\\N"}'
                        else: value='synthetic 雪\t\\N\n'
                        values.append(value)
                    cols=[c[0] for c in table['columns']]
                    if name=='event_details': cols=['rowid']+cols; values=[77]+values
                    db.execute('INSERT INTO "'+name+'" ('+model.quoted(cols)+') VALUES ('+','.join('?' for _ in cols)+')',values)
                    if kind=='effects' and name=='exceptions':
                        db.execute('INSERT INTO exceptions VALUES(NULL)'); db.execute('INSERT INTO exceptions VALUES(NULL)')
                if kind=='capture': db.execute("UPDATE sqlite_sequence SET seq=10000 WHERE name='capture_events'")


def exercise(database,factory):
    model.require(model.DATABASE.fullmatch(database) is not None)
    with tempfile.TemporaryDirectory(prefix='sentinel-v2-copy-proof-') as root:
        fixtures(root)
        with ExitStack() as stack:
            sources={kind:stack.enter_context(model.source(Path(root)/spec['filename'],kind)) for kind,spec in STORES.items()}
            db=factory()
            try:
                model.require(db.autocommit is False)
                with db.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout='3s'")
                    cursor.execute("SET LOCAL statement_timeout='30s'")
                    result=model.transfer(cursor,sources)
                    cursor.execute("SELECT autoincrement_highwater FROM operacional.alertad_v2_source_control WHERE store_kind='capture'")
                    model.require(cursor.fetchone()==(10000,))
                    cursor.execute("SELECT source_highwater FROM operacional.alertad_v2_table_control WHERE store_kind='effects' AND table_name='event_details'")
                    model.require(cursor.fetchone()==(77,))
                db.rollback()
                with db.cursor() as cursor: model.empty(cursor)
                db.rollback()
            finally:
                try: db.rollback()
                finally: db.close()
    result.update(tabelas=29,colunas_originais=135,rollback_confirmado=True,
        destino_isolado_vazio_confirmado=True,commit_dados_executado=False,
        highwater_diferente_do_max_id_preservado=True,rowids_com_lacunas_preservados=True,
        multiplos_nulls_em_chave_sqlite_preservados=True)
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',required=True)
    args=parser.parse_args(argv)
    try:
        model.require(model.DATABASE.fullmatch(args.database) is not None)
        from scripts.database.postgresql_backup import runtime_guard
        from services.operational_postgres_credentials import read_collector_password
        import psycopg
        runtime_guard(); password=read_collector_password()
        def factory():
            return psycopg.connect(host='127.0.0.1',port=5433,dbname=args.database,user='sentinel_collector',
                password=password,connect_timeout=5,autocommit=False,options='-c search_path=pg_catalog -c timezone=UTC')
        result=exercise(args.database,factory)
        result.update(modo='ensaio_modelo_alertad_v2_streaming_sql_revertido',banco_isolado=args.database,
            fontes_sinteticas_somente_temporarias=True,origens_reais_de_payload_nao_lidas=True,
            backend_producao_alterado=False,workers_v1_v2_alterados=False,
            ad_consultado=False,envios_executados=False,runtime_sql_v2_ainda_pendente=True,
            contas_payloads_bookmarks_tokens_e_segredos_exportados=False)
        print(json.dumps(result,indent=2)); return 0
    except Exception:
        print(json.dumps({'modo':'ensaio_modelo_v2_nao_confirmado','etapa':'copy_e_releitura_isolados',
            'backend_producao_alterado':False,'orientacao':'Preserve o novo isolado; envie somente o retorno, sem repetir automaticamente.'}))
        return 1


if __name__=='__main__': raise SystemExit(main())
