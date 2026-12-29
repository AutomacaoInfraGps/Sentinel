"""Synthetic worker-side directory and mailbox parity; never consults AD or sends notices."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from itertools import count
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from services import alertad_v2_capture_sql as core
from services.alertad_v2_directory_sql import PostgresDirectoryTasks, PostgresCommandMailbox, DATABASE
from services.alertad_v2.src.alertad_v2 import directory_tasks as rules
from services.alertad_v2.src.alertad_v2.mailbox import CommandMailbox
from scripts.database.rehearse_alertad_v2_capture_core import require

NOW = datetime(2026, 12, 25, 15, tzinfo=timezone.utc)  # Friday, Brasilia.
SCOPE = ('synthetic-z', 'synthetic-a')  # Deliberately not alphabetic admission order.


def sql_rows(store, *, controls=False):
    kind = store._connection.kind
    with store._connection.session() as cursor:
        result = {}
        for name, spec in core.STORES[kind]['tables'].items():
            cursor.execute('SELECT ' + ','.join(column[0] for column in spec['columns']) +
                           ' FROM operacional.alertad_v2_' + kind + '_' + name + ' ORDER BY source_order')
            result[name] = cursor.fetchall()
        if controls:
            cursor.execute('SELECT * FROM ' + core.TABLE_CONTROL + ' WHERE store_kind=%s ORDER BY table_name', (kind,))
            result['table_control'] = cursor.fetchall()
        return result


def reference_rows(store, kind):
    return {name: [tuple(row) for row in store._connection.execute('SELECT * FROM ' + name + ' ORDER BY rowid')]
            for name in core.STORES[kind]['tables']}


def preserved(journal):
    with journal._cursor() as cursor:
        result = {}
        for kind in ('capture', 'effects'):
            for name in core.STORES[kind]['tables']:
                cursor.execute('SELECT * FROM operacional.alertad_v2_' + kind + '_' + name + ' ORDER BY source_order LIMIT 5001')
                rows = cursor.fetchall()
                require(len(rows) <= 5000)
                result[kind, name] = rows
        for name in ('source_control', 'table_control'):
            cursor.execute('SELECT * FROM operacional.alertad_v2_' + name +
                           " WHERE store_kind IN ('capture','effects') ORDER BY store_kind,1,2")
            result[name] = cursor.fetchall()
        return result


class Reader:
    def __init__(self, *, password=None, lock=None, callback=None):
        self.password = password or rules.PasswordFacts(NOW - timedelta(days=8), NOW - timedelta(days=90))
        self.lock, self.callback = lock, callback

    def read_password(self, account):
        if self.callback:
            self.callback()
        return self.password

    def read_lockout(self, account):
        if self.callback:
            self.callback()
        if self.lock is None:
            raise rules.DirectoryUnavailable('synthetic unavailable')
        return rules.LockoutFacts(self.lock)


def exercise(database, factory, *, check_contention=True, on_stage=None):
    stage = on_stage or (lambda value: None)
    require(DATABASE.fullmatch(database) is not None)
    journal = core.PostgresCaptureJournal(database, factory)
    before_others = preserved(journal)
    tasks, mailbox = PostgresDirectoryTasks(database, factory), PostgresCommandMailbox(database, factory)
    stage('inicializacao_somente_diretorio_e_comandos_vazios')
    tasks.initialize_synthetic()
    mailbox.initialize_synthetic()
    with tempfile.TemporaryDirectory(prefix='sentinel-v2-directory-reference-') as temporary:
        with rules.IntegratedDirectoryTasks(Path(temporary) / 'directory.db') as reference, \
             CommandMailbox(Path(temporary) / 'commands.db', create=True) as ref_mailbox:
            pairs = ((reference, ref_mailbox), (tasks, mailbox))
            tokens = (count(1), count(1))

            def compare():
                require(sql_rows(tasks) == reference_rows(reference, 'directory'))
                require(sql_rows(mailbox) == reference_rows(ref_mailbox, 'commands'))

            def both(operation):
                results = []
                for index, (directory, commands) in enumerate(pairs):
                    with patch.object(rules, 'uuid4', side_effect=lambda: SimpleNamespace(hex=f'{next(tokens[index]):032x}')):
                        results.append(operation(directory, commands))
                require(results[0] == results[1])
                compare()
                return results[1]

            stage('dia_brasilia_senha_e_avisos_sem_envio')
            both(lambda d, m: d.sync_accounts(SCOPE))
            both(lambda d, m: d.plan_day(now=NOW))
            both(lambda d, m: d.plan_notices(now=NOW))
            require(tasks.notices() == ())  # Daily work is still pending.
            both(lambda d, m: d.run_due(Reader(), now=NOW, limit=20))
            both(lambda d, m: d.plan_notices(now=NOW))
            notices = tasks.notices()
            require(len(notices) == 2 and {n['channel'] for n in notices} == {'teams', 'email'})
            both(lambda d, m: d.plan_day(now=NOW))
            both(lambda d, m: d.plan_notices(now=NOW))
            require(tasks.notices() == notices)
            require(tasks.password_view(SCOPE[0], now=NOW)['status'] == 'expired')

            stage('mailbox_heartbeat_reuso_idempotencia_e_manual')
            require(both(lambda d, m: m.request(SCOPE, now=NOW, request_id='1'*32))['status'] == 'unavailable')
            both(lambda d, m: m.touch(SCOPE, now=NOW))
            request = both(lambda d, m: m.request(SCOPE, now=NOW, request_id='1'*32))
            reused = both(lambda d, m: m.request(SCOPE, now=NOW, request_id='2'*32))
            require(reused['reused'] and reused['id'] == request['id'])
            both(lambda d, m: m.consume(d, now=NOW))
            both(lambda d, m: m.consume(d, now=NOW))
            changed = Reader(password=rules.PasswordFacts(NOW + timedelta(days=30), NOW))
            both(lambda d, m: d.run_due(changed, now=NOW, limit=20))
            both(lambda d, m: m.consume(d, now=NOW))
            require(mailbox.status('1'*32, now=NOW)['status'] == 'done')
            both(lambda d, m: d.plan_notices(now=NOW))
            require(tasks.notices() == notices)  # Manual refresh sends no new notice.
            require(both(lambda d, m: m.request(SCOPE, now=NOW+timedelta(seconds=91), request_id='3'*32))['status'] == 'unavailable')
            both(lambda d, m: m.request(SCOPE, now=NOW, request_id='3'*32))
            both(lambda d, m: m.consume(d, now=NOW))
            both(lambda d, m: m.consume(d, now=NOW+timedelta(minutes=15)))
            require(mailbox.status('3'*32, now=NOW+timedelta(minutes=15))['status'] == 'expired')

            stage('bloqueio_revisao_evento_atrasado_e_limite_tres_consultas')
            both(lambda d, m: d.record_lockout(SCOPE[0], 'lock-one', at=NOW, locked=True))
            both(lambda d, m: d.record_lockout(SCOPE[0], 'lock-one', at=NOW, locked=True))
            for minutes in (65, 70, 75, 80):
                both(lambda d, m: d.run_due(Reader(), now=NOW+timedelta(minutes=minutes), limit=20))
            require(tasks.lockout_view(SCOPE[0])['locked'] == 1)
            require(tasks.lockout_view(SCOPE[0])['error'] == 'directory_unavailable')
            lock_jobs = [row for row in sql_rows(tasks)['jobs'] if row[2] == 'lockout']
            require(len(lock_jobs) == 3)
            both(lambda d, m: d.record_lockout(SCOPE[0], 'late-unlock', at=NOW+timedelta(minutes=60), locked=False))
            require(tasks.lockout_view(SCOPE[0])['locked'] == 1)
            both(lambda d, m: d.record_lockout(SCOPE[0], 'lock-two', at=NOW+timedelta(minutes=81), locked=True))
            both(lambda d, m: d.run_due(Reader(lock=False), now=NOW+timedelta(minutes=146), limit=20))
            require(tasks.lockout_view(SCOPE[0])['locked'] == 0)
            require(sum(n['kind'] == 'ad_unlocked' for n in tasks.notices()) == 1)

            stage('consulta_fora_da_transacao_e_escopo_alterado')
            both(lambda d, m: d.request_refresh('scope-change', [SCOPE[1]], now=NOW))
            def disable_during_read(d, m):
                def callback():
                    if d is tasks:
                        require(d._connection.current is None)
                        PostgresDirectoryTasks(database, factory).sync_accounts([SCOPE[0]])
                    else:
                        d.sync_accounts([SCOPE[0]])
                return d.run_due(Reader(callback=callback), now=NOW, limit=1)
            both(disable_during_read)
            require(sql_rows(tasks)['jobs'][-1][8] == 'cancelled')
            both(lambda d, m: d.sync_accounts(SCOPE))

            stage('interrupcao_e_token_antigo_nao_finaliza')
            both(lambda d, m: d.request_refresh('interrupted', [SCOPE[0]], now=NOW))
            def interrupt(d, m):
                def callback():
                    other = PostgresDirectoryTasks(database, factory) if d is tasks else d
                    other.recover_interrupted()  # Simulated restart, not a real ownership claim.
                return d.run_due(Reader(callback=callback), now=NOW, limit=1)
            both(interrupt)
            require(tasks.password_view(SCOPE[0], now=NOW)['status'] == 'unavailable')
            require(sql_rows(tasks)['jobs'][-1][8] == 'failed')

            stage('claim_nao_e_repetido_durante_consulta')
            both(lambda d, m: d.request_refresh('exclusive-query', [SCOPE[0]], now=NOW))
            def exclusive_query(d, m):
                def callback():
                    other = PostgresDirectoryTasks(database, factory) if d is tasks else d
                    require(other.run_due(Reader(), now=NOW, limit=1) == 0)
                return d.run_due(Reader(callback=callback), now=NOW, limit=1)
            both(exclusive_query)

            stage('rollback_inclui_contadores_e_commit_incerto_reconciliado')
            before = sql_rows(tasks, controls=True)
            with patch.object(tasks, '_commit', side_effect=RuntimeError('synthetic failure')):
                try:
                    tasks.request_refresh('rollback', SCOPE, now=NOW)
                    raise AssertionError('rollback hook did not fail')
                except core.CaptureSQLError:
                    pass
            require(sql_rows(tasks, controls=True) == before)
            @contextmanager
            def uncertain_factory():
                with factory() as connection:
                    yield connection
                raise RuntimeError('synthetic receipt lost after commit')
            try:
                PostgresDirectoryTasks(database, uncertain_factory).request_refresh('uncertain', SCOPE, now=NOW)
                raise AssertionError('uncertain commit not reported')
            except core.CaptureSQLError as error:
                require(error.code == 'commit_incerto')
            reference.request_refresh('uncertain', SCOPE, now=NOW)
            compare()
            before = sql_rows(tasks, controls=True)
            both(lambda d, m: d.request_refresh('uncertain', SCOPE, now=NOW))
            require(sql_rows(tasks, controls=True) == before)

            if check_contention:
                stage('exclusao_entre_conexoes_e_snapshot_estavel')
                for store, other in ((tasks, PostgresDirectoryTasks(database, factory)),
                                     (mailbox, PostgresCommandMailbox(database, factory))):
                    before = sql_rows(store, controls=True)
                    with store._transaction():
                        try:
                            with other._transaction():
                                raise AssertionError('concurrent writer acquired active lock')
                        except core.CaptureSQLBusy:
                            pass
                    require(sql_rows(store, controls=True) == before)
                with tasks._connection.session() as cursor:
                    query = 'SELECT count(*) FROM operacional.alertad_v2_directory_requests'
                    cursor.execute(query)
                    old = cursor.fetchone()
                    PostgresDirectoryTasks(database, factory).request_refresh('snapshot', SCOPE, now=NOW)
                    reference.request_refresh('snapshot', SCOPE, now=NOW)
                    cursor.execute(query)
                    require(cursor.fetchone() == old)
                compare()
            stage('preservacao_de_captura_e_efeitos')
            require(preserved(journal) == before_others)
    tasks.close()
    mailbox.close()
    return dict(onze_tabelas_conferem_com_referencia_sqlite=True,
        dia_brasilia_e_avisos_idempotentes_conferidos=True,
        consulta_fora_da_transacao_sql_conferida=True,
        mailbox_reuso_heartbeat_expiracao_e_resultado_conferidos=True,
        manual_nao_gera_novos_avisos=True,
        ad_inconclusivo_nao_desbloqueia_e_limita_tres_consultas=True,
        evento_atrasado_nao_sobrescreve_confirmacao=True,
        escopo_alterado_e_token_antigo_recusados=True,
        claim_nao_repetido_durante_consulta=True,
        rollback_inclui_contadores_internos=True,
        commit_incerto_reconciliado_sem_duplicar=True,
        disputa_e_snapshot_postgresql_conferidos=check_contention,
        captura_e_efeitos_anteriores_preservados=True,
        avisos_somente_intencoes_sem_envio=True,
        integracao_worker_web_e_separacao_de_roles_ainda_pendentes=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True)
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
            return psycopg.connect(host='127.0.0.1', port=5433, dbname=args.database, user='sentinel_collector',
                password=password, connect_timeout=5, autocommit=False, options='-c search_path=pg_catalog -c timezone=UTC')
        result = exercise(args.database, factory, on_stage=lambda value: stage.__setitem__(0, value))
        result.update(modo='ensaio_diretorio_mailbox_alertad_v2_sql_isolado', banco_isolado=args.database,
            dados_sinteticos_somente_na_nova_copia=True, referencia_sqlite_somente_temporaria=True,
            backend_producao_alterado=False, workers_v1_v2_alterados=False, fontes_reais_v2_acessadas=False,
            ad_consultado=False, envios_externos_executados=False, runtime_completo_e_ativacao_pendentes=True,
            contas_payloads_bookmarks_tokens_e_segredos_exportados=False)
        print(json.dumps(result, indent=2))
        return 0
    except Exception as error:
        print(json.dumps(dict(modo='ensaio_diretorio_v2_nao_confirmado', etapa=stage[0],
            codigo=error.code if isinstance(error, core.CaptureSQLError) else 'nao_confirmado',
            sqlstate=error.sqlstate if isinstance(error, core.CaptureSQLError) else None,
            backend_producao_alterado=False, orientacao='Preserve os isolados; envie o retorno sem repetir automaticamente.')))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
