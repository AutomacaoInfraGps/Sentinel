"""Run actual V2 orchestration with synthetic source/AD over an owned SQL clone."""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from services import alertad_v2_capture_sql as core
from services.alertad_v2_worker_lease import WorkerLease, DATABASE, NAMESPACE, RESOURCE, HELD, FENCE
from services.alertad_v2_sql_runtime import SQLWorker
from services.alertad_v2_publication_sql import PostgresPublication, PREFIX
from services.alertad_v2_directory_sql import PostgresCommandMailbox
from services.alertad_v2.src.alertad_v2.simulated import SimulatedLog
from services.alertad_v2.src.alertad_v2.contracts import Envelope
from services.alertad_v2.src.alertad_v2.directory_tasks import PasswordFacts, LockoutFacts
from scripts.database.rehearse_alertad_v2_capture_core import require

NOW = datetime(2026, 12, 29, 13, tzinfo=timezone.utc)


class Reader:
    def __init__(self):
        self.calls = 0

    def read_password(self, account):
        self.calls += 1
        return PasswordFacts(NOW-timedelta(days=10), NOW-timedelta(days=90))

    def read_lockout(self, account):
        self.calls += 1
        return LockoutFacts(False)


def scalar(factory, sql, params=()):
    with factory() as connection:
        with connection.cursor() as cursor:
            cursor.execute(sql, params)
            return cursor.fetchone()


def count_processed(factory):
    return scalar(factory, 'SELECT count(*) FROM '+PREFIX+'effects_processed WHERE event_key LIKE %s', ('owned-runtime-%',))[0]


def check_prestart(database, factory):
    """Resume only the pre-worker failure: readonly, never reset a generation."""
    require(DATABASE.fullmatch(database) is not None)
    store = PostgresPublication(database, factory)
    with store.source() as source:
        cursor = source.cursor
        cursor.execute('SELECT version,epoch,owner_pid,scope_revision FROM '+FENCE+' WHERE id=1')
        if cursor.fetchone() != (1,0,None,None):
            raise core.CaptureSQLError('retomada_recusada')
        cursor.execute('SELECT 1 FROM '+PREFIX+'retention_progress LIMIT 1')
        if cursor.fetchone() is not None:
            raise core.CaptureSQLError('retomada_recusada')
        for table in ('capture_capture_events','effects_processed','effects_event_details'):
            cursor.execute('SELECT 1 FROM '+PREFIX+table+' WHERE event_key LIKE %s LIMIT 1', ('owned-runtime-%',))
            if cursor.fetchone() is not None:
                raise core.CaptureSQLError('retomada_recusada')
        cursor.execute('SELECT 1 FROM '+PREFIX+'commands_commands WHERE id=%s', ('a'*32,))
        if cursor.fetchone() is not None or not 1 <= len(source.scope.accounts) <= 5:
            raise core.CaptureSQLError('retomada_recusada')
    return dict(modo='conferencia_preinicio_runtime_sql_somente_leitura',retomada_contexto_inicial_confirmada=True,
        geracao_worker=0,gravacoes_executadas=False,novo_banco_criado=False,jobs_executados=False,
        backend_producao_alterado=False)


def event(number, sid):
    return Envelope('owned-runtime-'+str(number), NOW+timedelta(seconds=number-30), json.dumps({
        'kind': 'authentication', 'event_id': 4771, 'outcome': 'failure', 'account_id': sid,
        'account_name': 'synthetic-worker', 'ip_address': '192.0.2.1'}))


def until(worker, predicate, *, seconds=20):
    deadline = time.monotonic()+seconds
    while time.monotonic()<deadline:
        worker.step()
        if predicate():
            return
        time.sleep(.03)
    raise ValueError('runtime_sintetico_nao_concluido_no_prazo')


def exercise(database, factory, *, check_contention=True, on_stage=None):
    stage = on_stage or (lambda value: None)
    require(DATABASE.fullmatch(database) is not None)
    plain = PostgresPublication(database, factory)
    stage('contexto_sintetico_e_escopo_sql')
    with plain.source() as source:
        selected = tuple(sorted(source.scope.accounts))
    require(1 <= len(selected) <= 5)
    stage('conferencia_eventos_sinteticos_anteriores')
    require(count_processed(factory) == 0)
    log = SimulatedLog([event(number, selected[0]) for number in range(6)], page_size=3)
    log.generation = 'synthetic-owned-runtime-generation'
    reader = Reader()

    def worker():
        return SQLWorker(database, factory, log, clock=lambda: NOW, free_bytes=lambda: 2**40,
            directory_accounts=selected, directory_reader=reader, source_name='synthetic-owned-runtime',
            directory_poll=.1, publication_poll=.2, retention_budget=.5)

    stage('runtime_original_diretorio_e_publicacao_sql')
    with worker() as active:
        until(active, lambda: count_processed(factory)==6 and active.directory.first_round.is_set() and active.publication.ready.is_set())
        require(active.directory._terminal_error is None and active.publication._error is None)
        try:
            WorkerLease(database, factory).acquire()
            raise AssertionError('second worker admitted')
        except core.CaptureSQLError as error:
            require(error.code == 'worker_ja_executando')
        with PostgresCommandMailbox(database, active.owner.guarded_factory) as mailbox:
            response = mailbox.request(selected, now=NOW, request_id='a'*32)
            require(response.get('id') == 'a'*32)
            until(active, lambda: mailbox.status('a'*32, now=NOW)['status'] in {'done','partial'})
            require(mailbox.status('a'*32, now=NOW)['status'] == 'done')
        require(reader.calls > 0)
        log.extend([event(6, selected[0])])
        until(active, lambda: count_processed(factory)==7)
        failures = active.effects.account(selected[0])['failures_total']
        alerts = tuple(row['alert_id'] for row in active.effects.alerts())
        # Wait for the real background publisher; do not create another writer
        # by calling publish concurrently from this main test thread.
        until(active, lambda: next(row for row in plain.read(now=NOW)['accounts'] if row['account_sid']==selected[0])['failures_last_hour']==active.effects.account(selected[0])['failures_hour'])
        require(len(plain.read(now=NOW)['accounts']) == len(selected))
        require(active.runtime._health['external_messages'] == 0)
        stage('parada_ordenada')
    health = plain.read(now=NOW)['health']
    require(health['status']=='stopped' and health['directory']['status']=='stopped' and health['publication']['status']=='stopped')
    require(scalar(factory, 'SELECT count(*) FROM '+PREFIX+'commands_worker') == (0,))

    stage('reinicio_sem_duplicacao_e_continuidade')
    with worker() as restarted:
        until(restarted, lambda: restarted.directory.first_round.is_set() and restarted.publication.ready.is_set())
        for _ in range(2):
            restarted.step()
        require(count_processed(factory)==7)
        require(restarted.effects.account(selected[0])['failures_total']==failures)
        require(tuple(row['alert_id'] for row in restarted.effects.alerts())==alerts)
        log.extend([event(7, selected[0])])
        until(restarted, lambda: count_processed(factory)==8)
        require(restarted.effects.account(selected[0])['failures_total']==failures+1)

    stage('conexao_antiga_aberta_e_geracao_nova')
    old = WorkerLease(database, factory).acquire()
    new = None
    try:
        if check_contention:
            # Independent component heartbeats must not wait behind panel publication.
            owned_store = PostgresPublication(database, old.guarded_factory)
            with owned_store.journal._cursor() as cursor:
                cursor.execute('SELECT revision FROM '+PREFIX+"component_health WHERE component='runtime'")
                revision = cursor.fetchone()[0]
            with owned_store.journal._cursor(write=True,resource='publication'):
                owned_store.put_health('runtime', {'heartbeat_utc':NOW.isoformat(),'status':'stopped','external_messages':0}, expected_revision=revision)
        try:
            with old.guarded_factory() as opened_before_takeover:
                with old.db.cursor() as cursor:
                    cursor.execute('SELECT pg_advisory_unlock(%s::integer,%s::integer)', (NAMESPACE, RESOURCE))
                old.db.commit()  # Keep an old working connection open across takeover.
                new = WorkerLease(database, factory).acquire()
                require(new.token[0] > old.token[0])
                with opened_before_takeover.cursor() as cursor:
                    cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
                    cursor.execute('UPDATE '+PREFIX+'component_health SET revision=revision+1')
                raise AssertionError('old open connection wrote under a new generation')
        except core.CaptureSQLError as error:
            require(error.code == 'worker_lock_perdido')
        old.release()
        require(new is not None)
        new.assert_active()  # An old release must never clear the new owner.
    finally:
        if new is not None:
            new.release()
        old.release()

    stage('perda_de_sessao_reverte_transacao_em_voo')
    old = WorkerLease(database, factory).acquire()
    next_owner = WorkerLease(database, factory)
    acquired, failure = threading.Event(), []
    takeover = None
    before = scalar(factory, 'SELECT payload_text FROM '+PREFIX+"component_health WHERE component='runtime'")
    def acquire_next():
        try:
            next_owner.acquire()
            acquired.set()
        except BaseException as error:
            failure.append(error)
    try:
        guarded_journal = core.PostgresCaptureJournal(database, old.guarded_factory)
        try:
            with guarded_journal._cursor(write=True, resource='health_runtime') as cursor:
                cursor.execute('UPDATE '+PREFIX+"component_health SET payload_text=%s WHERE component='runtime'",
                    (json.dumps({'heartbeat_utc': NOW.isoformat(), 'status':'synthetic-uncommitted'}),))
                old.db.close()
                if check_contention:
                    # The next epoch cannot become active before this old transaction ends.
                    takeover = threading.Thread(target=acquire_next, name='synthetic-v2-takeover', daemon=True)
                    takeover.start()
                    deadline=time.monotonic()+2
                    blocked=False
                    while time.monotonic()<deadline and not acquired.is_set() and not failure:
                        if next_owner.db is not None:
                            pid=next_owner.db.info.backend_pid
                            blocked=scalar(factory, "SELECT EXISTS(SELECT 1 FROM pg_catalog.pg_locks WHERE pid=%s AND NOT granted)",(pid,))[0]
                            if blocked:
                                break
                        time.sleep(.01)
                    require(blocked and not acquired.is_set())
            raise AssertionError('a lost session committed the in-flight write')
        except core.CaptureSQLError as error:
            require(error.code == 'worker_lock_perdido')
        if takeover is not None:
            takeover.join(timeout=5)
            require(not takeover.is_alive() and acquired.is_set() and not failure)
            next_owner.assert_active()
        require(scalar(factory, 'SELECT payload_text FROM '+PREFIX+"component_health WHERE component='runtime'") == before)
        try:
            old.assert_active()
            raise AssertionError('lost owner continued')
        except core.CaptureSQLError:
            pass
    finally:
        if takeover is not None:
            takeover.join(timeout=5)
        next_owner.release()
        old.release()

    stage('escritor_sem_fence_recusado')
    try:
        with core.PostgresCaptureJournal(database, factory)._cursor(write=True):
            raise AssertionError('unfenced worker writer admitted')
    except core.CaptureSQLError as error:
        require(error.code == 'worker_lock_ausente')
    return dict(runtime_original_com_captura_diretorio_publicacao_sql=True,
        manual_worker_e_resultado_da_mailbox_conferidos=True,
        segundo_worker_recusado=True, reinicio_sem_duplicar_efeitos_conferido=True,
        continuidade_apos_reinicio_conferida=True, health_e_parada_ordenada_conferidos=True,
        conexao_antiga_rejeitada_pela_nova_geracao=True, liberacao_antiga_preserva_novo_dono=True,
        perda_de_sessao_reverte_gravacao_em_voo=True,
        takeover_aguarda_transacao_antiga=check_contention,
        heartbeats_independentes_da_trava_de_publicacao=check_contention,
        escrita_sem_fence_recusada=True, adaptadores_nao_abrem_sqlite_ou_health_local=True,
        admissao_web_roles_launcher_e_ativacao_ainda_pendentes=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True)
    parser.add_argument('--check-prestart',action='store_true')
    args = parser.parse_args(argv)
    stage = ['conexao_isolada']
    try:
        require(DATABASE.fullmatch(args.database) is not None)
        from scripts.database.postgresql_backup import runtime_guard
        from services.operational_postgres_credentials import read_collector_password
        import psycopg
        runtime_guard()
        password = read_collector_password()
        def factory():
            return psycopg.connect(host='127.0.0.1',port=5433,dbname=args.database,user='sentinel_collector',
                password=password,connect_timeout=5,autocommit=False,options='-c search_path=pg_catalog -c timezone=UTC')
        if args.check_prestart:
            stage[0]='conferencia_preinicio_somente_leitura'
            print(json.dumps(check_prestart(args.database,factory),indent=2))
            return 0
        result=exercise(args.database,factory,on_stage=lambda value:stage.__setitem__(0,value))
        result.update(modo='ensaio_runtime_alertad_v2_sql_isolado',banco_isolado=args.database,
            dados_sinteticos_somente_na_nova_copia=True,backend_producao_alterado=False,workers_v1_v2_alterados=False,
            fontes_reais_v2_acessadas=False,ad_consultado=False,envios_externos_executados=False,
            contas_payloads_bookmarks_tokens_e_segredos_exportados=False)
        print(json.dumps(result,indent=2))
        return 0
    except Exception as error:
        print(json.dumps(dict(modo='ensaio_runtime_v2_nao_confirmado',etapa=stage[0],
            tipo=type(error).__name__ if type(error).__name__ in {'CaptureSQLError','CaptureSQLBusy','ValueError','TypeError','AssertionError','ProgrammingError','OperationalError','InterfaceError','RuntimeError'} else 'nao_classificado',
            codigo=error.code if isinstance(error,core.CaptureSQLError) else 'nao_confirmado',
            sqlstate=error.sqlstate if isinstance(error,core.CaptureSQLError) else None,
            backend_producao_alterado=False,orientacao='Preserve os isolados; envie o retorno sem repetir automaticamente.')))
        return 1


if __name__=='__main__':
    raise SystemExit(main())
