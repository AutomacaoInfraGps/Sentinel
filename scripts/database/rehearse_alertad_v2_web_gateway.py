"""Prove API ACLs/RPC contracts in a synthetic clone, never a real web login."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import getpass
import json
from pathlib import Path
import sys
import tempfile
import time

ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))
from services import alertad_v2_capture_sql as core
from services.alertad_v2_web_gateway import WebGateway,DATABASE,call,command
from services.alertad_v2_publication_sql import PostgresPublication,PREFIX
from services.alertad_v2_worker_lease import WorkerLease
from services.alertad_v2_directory_sql import PostgresDirectoryTasks,PostgresCommandMailbox
from services.alertad_v2.src.alertad_v2.mailbox import CommandMailbox
from services.alertad_v2.src.alertad_v2.directory_tasks import PasswordFacts,LockoutFacts
from scripts.database.rehearse_alertad_v2_capture_core import require


def scalar(factory,sql,params=()):
    with factory() as connection:
        with connection.cursor() as cursor:
            cursor.execute(sql,params)
            return cursor.fetchone()


def permissions(api_factory):
    with api_factory() as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_user,inet_server_port()")
            require(cursor.fetchone()==('sentinel_api',5433))
            cursor.execute("""SELECT c.oid,c.relname FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname='operacional' AND c.relkind='r' AND c.relname LIKE %s""",('alertad_v2_%',))
            relations=cursor.fetchall()
            require(len(relations)==39)
            for oid,name in relations:
                cursor.execute("SELECT bool_or(pg_catalog.has_table_privilege(current_user,%s::oid,p)) FROM unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE','REFERENCES','TRIGGER','MAINTAIN']) p",(oid,))
                require(cursor.fetchone()==(False,))
                cursor.execute("SELECT bool_or(pg_catalog.has_any_column_privilege(current_user,%s::oid,p)) FROM unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p",(oid,))
                require(cursor.fetchone()==(False,))
            cursor.execute("SELECT pg_catalog.has_function_privilege(current_user,'operacional.alertad_v2_web_status_internal(text,timestamptz)','EXECUTE')")
            require(cursor.fetchone()==(False,))
            cursor.execute("SELECT pg_catalog.has_schema_privilege(current_user,'operacional','CREATE')")
            require(cursor.fetchone()==(False,))
    # Actual permission failure, not merely ACL inspection; WHERE false cannot change data.
    for sql in ('SELECT * FROM operacional.alertad_v2_capture_capture_events LIMIT 0',
                'UPDATE operacional.alertad_v2_worker_fence SET epoch=epoch WHERE false',
                'UPDATE operacional.alertad_v2_component_health SET revision=revision WHERE false'):
        denied=False
        with api_factory() as connection:
            try:
                with connection.cursor() as cursor:
                    cursor.execute(sql)
            except Exception as error:
                denied=getattr(error,'sqlstate',None)=='42501'
            finally:
                connection.rollback()
        require(denied)
    return len(relations)


class RoleSession:
    """Native proof only: SET ROLE after SET TRANSACTION and before any data query."""
    def __init__(self,connection):
        self.connection,self.selected=connection,False

    @contextmanager
    def cursor(self):
        with self.connection.cursor() as cursor:
            yield RoleCursor(cursor,self)

    def rollback(self):
        self.connection.rollback()
        self.selected=False


class RoleCursor:
    def __init__(self,cursor,session):
        self.cursor,self.session=cursor,session

    def execute(self,sql,params=()):
        if not sql.startswith('SET TRANSACTION ') and not self.session.selected:
            self.cursor.execute('SET LOCAL ROLE sentinel_api')
            self.session.selected=True
        self.cursor.execute(sql,params)

    def __getattr__(self,name):
        return getattr(self.cursor,name)


def exercise(database,collector_factory,api_factory,*,on_stage=None):
    stage=on_stage or (lambda value:None)
    require(DATABASE.fullmatch(database) is not None)
    stage('permissoes_efetivas_api')
    private_count=permissions(api_factory)
    api=WebGateway(database,api_factory)
    plain=PostgresPublication(database,collector_factory)
    with plain.source() as source:
        selected=tuple(sorted(source.scope.accounts))
    require(1<=len(selected)<=5)
    stage('fixtures_de_health_com_relogio_do_banco')
    # Only synthetic health in the NEW clone is aligned with server time. Event,
    # observation and history dates from the template are not rewritten.
    with collector_factory() as connection:
        with connection.cursor() as cursor:
            cursor.execute('SELECT current_database(),current_user,inet_server_port()')
            require(cursor.fetchone()==(database,'sentinel_collector',5433))
            cursor.execute('SELECT owner_pid FROM '+PREFIX+'worker_fence WHERE id=1')
            require(cursor.fetchone()==(None,))
            cursor.execute('SELECT clock_timestamp()')
            instant=cursor.fetchone()[0]
            cursor.execute('SELECT component,payload_text FROM '+PREFIX+'component_health')
            rows=cursor.fetchall()
            for component,text in rows:
                body=json.loads(text)
                body.update(heartbeat_utc=instant.isoformat(),status='running')
                body.pop('stop_reason',None)
                cursor.execute('UPDATE '+PREFIX+'component_health SET revision=revision+1,payload_text=%s WHERE component=%s',
                               (json.dumps(body,separators=(',',':')),component))
    origin=time.monotonic()
    def now():
        return instant+timedelta(seconds=time.monotonic()-origin)
    class Reader:
        def read_password(self,account):
            return PasswordFacts(now()+timedelta(days=30),now()-timedelta(days=1))

        def read_lockout(self,account):
            return LockoutFacts(False)
    with WorkerLease(database,collector_factory) as owner:
        owned=PostgresPublication(database,owner.guarded_factory)
        with PostgresDirectoryTasks(database,owner.guarded_factory) as tasks, PostgresCommandMailbox(database,owner.guarded_factory) as mailbox:
            tasks.sync_accounts(selected)
            tasks.recover_interrupted()
            mailbox.touch(selected,now=now())
            owned.publish(now=now())
            stage('pedido_manual_com_contrato_original')
            with tempfile.TemporaryDirectory(prefix='sentinel-api-reference-') as temporary:
                with CommandMailbox(Path(temporary)/'commands.db',create=True) as reference:
                    with api.cursor(write=True) as cursor:
                        wire=call(cursor,'request',('b'*32,))
                    at=datetime.fromisoformat(wire['evaluated_at_utc'])
                    reference.touch(selected,now=at)
                    expected=reference.request(selected,now=at,request_id='b'*32)
                    require(command(wire)==expected)
                    sql_pair=scalar(collector_factory,'SELECT digest,targets FROM '+PREFIX+'commands_commands WHERE id=%s',('b'*32,))
                    ref_pair=tuple(reference._one('SELECT digest,targets FROM commands WHERE id=?',('b'*32,)))
                    require(sql_pair==ref_pair)
                    reused=api.request(allowed=True,request_id='c'*32)
                    expected=reference.request(selected,now=now(),request_id='c'*32)
                    require(reused==expected and reused.get('reused') and reused['id']=='b'*32)
                mailbox.consume(tasks,now=now())
                tasks.run_due(Reader(),now=now(),limit=20,clock=now)
                mailbox.consume(tasks,now=now())
                require(api.status('b'*32,allowed=True)==mailbox.status('b'*32,now=now()))
                require(api.status('b'*32,allowed=True)['status']=='done')
            stage('recibo_incerto_sem_repeticao_cega')
            @contextmanager
            def uncertain_api():
                with api_factory() as connection:
                    yield connection
                raise RuntimeError('synthetic lost API receipt')
            try:
                WebGateway(database,uncertain_api).request(allowed=True,request_id='d'*32)
                raise AssertionError('uncertain API commit not reported')
            except core.CaptureSQLError as error:
                require(error.code=='commit_incerto' and error.request_id=='d'*32)
            count_before=scalar(collector_factory,'SELECT count(*) FROM '+PREFIX+'commands_commands')
            require(api.request(allowed=True,request_id='d'*32)['id']=='d'*32)
            require(scalar(collector_factory,'SELECT count(*) FROM '+PREFIX+'commands_commands')==count_before)
            mailbox.consume(tasks,now=now())
            tasks.run_due(Reader(),now=now(),limit=20,clock=now)
            mailbox.consume(tasks,now=now())
            require(api.status('d'*32,allowed=True)['status']=='done')
            stage('escopo_e_paginas_no_servidor')
            try:
                with api.cursor() as cursor:
                    call(cursor,'details',('outside',0,20))
                raise AssertionError('server exposed an out-of-scope account')
            except PermissionError:
                pass
            try:
                with api.cursor() as cursor:
                    call(cursor,'details',(selected[0],10001,20))
                raise AssertionError('server accepted oversized offset')
            except ValueError:
                pass
            owned.publish(now=now())
            # Freeze the actor's data before comparing reads. There is no real
            # capture or AD process in this proof, and no API can publish health.
            for component in ('runtime','directory'):
                port_body={'heartbeat_utc':now().isoformat(),'status':'stopped','external_messages':0}
                with owned.journal._cursor() as cursor:
                    cursor.execute('SELECT revision FROM '+PREFIX+'component_health WHERE component=%s',(component,))
                    revision=cursor.fetchone()[0]
                owned.put_health(component,port_body,expected_revision=revision)
            owned.publish(now=now())
            stage('painel_sino_e_detalhes_equivalentes')
            at=now()
            require(api.monitor(allowed=True,now=at,limit=100)==plain.read(now=at,limit=100))
            require(api.notifications(allowed=True,now=at,limit=100)==plain.read(now=at,limit=100,notifications=True))
            for offset in (0,1,3,10,10000):
                require(api.monitor(allowed=True,now=at,sid=selected[0],offset=offset,limit=2)==plain.read(now=at,sid=selected[0],offset=offset,limit=2))
            before=scalar(collector_factory,'SELECT count(*) FROM '+PREFIX+'commands_commands')
            require(api.request(allowed=True,request_id='e'*32)['status']=='unavailable')
            require(scalar(collector_factory,'SELECT count(*) FROM '+PREFIX+'commands_commands')==before)
            with mailbox._transaction():
                mailbox._connection.execute('DELETE FROM worker')
    try:
        WebGateway(database,collector_factory).monitor(allowed=True,now=now())
        raise AssertionError('API client used collector identity')
    except core.CaptureSQLError as error:
        require(error.code=='identidade_api_divergente')
    return dict(role_api_sem_acesso_direto_as_tabelas=True,tabelas_privadas_conferidas=private_count,
        helper_interno_e_criacao_de_objetos_recusados=True,pedido_manual_e_digest_conferem_com_referencia=True,
        reuso_idempotencia_consumo_e_resultado_conferidos=True,recibo_incerto_reconciliado_sem_duplicar=True,
        painel_sino_e_detalhes_equivalentes=True,escopo_e_limites_impostos_no_servidor=True,
        coletor_parado_recusa_pedido_sem_gravar=True,cliente_api_recusa_identidade_collector=True,
        prova_de_privilegios_por_set_role=True,login_e_dpapi_api_reais_validados=False,
        selecao_web_launcher_e_ativacao_ainda_pendentes=True)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',required=True)
    args=parser.parse_args(argv)
    stage=['conexao_isolada']
    try:
        require(DATABASE.fullmatch(args.database) is not None)
        from scripts.database.postgresql_backup import runtime_guard
        from services.operational_postgres_credentials import read_collector_password
        import psycopg
        runtime_guard()
        password=read_collector_password()
        admin_password=getpass.getpass('Senha SQL sentinel_admin (somente prova da role no isolado): ')
        def collector():
            return psycopg.connect(host='127.0.0.1',port=5433,dbname=args.database,user='sentinel_collector',password=password,
                connect_timeout=5,autocommit=False,options='-c search_path=pg_catalog -c timezone=UTC')
        @contextmanager
        def api():
            with psycopg.connect(host='127.0.0.1',port=5433,dbname=args.database,user='sentinel_admin',password=admin_password,
                connect_timeout=5,autocommit=False,options='-c search_path=pg_catalog -c timezone=UTC') as connection:
                yield RoleSession(connection)
        result=exercise(args.database,collector,api,on_stage=lambda value:stage.__setitem__(0,value))
        result.update(modo='ensaio_gateway_web_alertad_v2_sql_isolado',banco_isolado=args.database,
            dados_sinteticos_somente_na_nova_copia=True,health_sintetico_alinhado_ao_relogio_sql=True,
            backend_producao_alterado=False,workers_v1_v2_alterados=False,fontes_reais_v2_acessadas=False,
            ad_consultado=False,envios_externos_executados=False,roles_globais_e_memberships_alteradas=False,
            contas_payloads_bookmarks_tokens_e_segredos_exportados=False)
        print(json.dumps(result,indent=2))
        return 0
    except Exception as error:
        print(json.dumps(dict(modo='ensaio_gateway_web_v2_nao_confirmado',etapa=stage[0],
            tipo=type(error).__name__ if type(error).__name__ in {'CaptureSQLError','PermissionError','ValueError','TypeError','AssertionError','OperationalError','ProgrammingError','RuntimeError'} else 'nao_classificado',
            codigo=error.code if isinstance(error,core.CaptureSQLError) else 'nao_confirmado',
            sqlstate=error.sqlstate if isinstance(error,core.CaptureSQLError) else getattr(error,'sqlstate',None),
            backend_producao_alterado=False,orientacao='Preserve os isolados; envie o retorno sem repetir automaticamente.')))
        return 1


if __name__=='__main__':
    raise SystemExit(main())
