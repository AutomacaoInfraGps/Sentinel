"""Compare the existing integrated rules against SQL using synthetic evidence only."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from services import alertad_v2_capture_sql as core
from services.alertad_v2_effects_sql import PostgresIntegratedEffects, DATABASE
from services.alertad_v2.src.alertad_v2.integrated import IntegratedEffects
from services.alertad_v2.src.alertad_v2.journal import SqliteCaptureJournal, EvidenceConflict
from services.alertad_v2.src.alertad_v2.detection import EventProcessor
from services.alertad_v2.src.alertad_v2.contracts import Envelope, PendingEvent, Lane
from scripts.database.rehearse_alertad_v2_capture_core import require

NOW = datetime(2026, 12, 28, 12, tzinfo=timezone.utc)


def auth(key, *, account='synthetic-account', code=4771, seconds=0, **extra):
    body = dict(kind='authentication', event_id=code, outcome='failure', account_id=account, account_name=account)
    body.update(extra)
    return Envelope(key, NOW + timedelta(seconds=seconds), json.dumps(body))


def lock(key, seconds, code, *, account='synthetic-lock'):
    return Envelope(key, NOW + timedelta(seconds=seconds), json.dumps(dict(kind='lockout', event_id=code,
                    account_id=account, account_name=account)))


def pending(*events):
    return tuple(PendingEvent(event, Lane.RECENT, NOW) for event in events)


def rows_sql(store):
    result = {}
    with store._connection.session() as cursor:
        for name, spec in core.STORES['effects']['tables'].items():
            cursor.execute('SELECT ' + ','.join(column[0] for column in spec['columns']) +
                           ' FROM operacional.alertad_v2_effects_' + name + ' ORDER BY source_order')
            result[name] = cursor.fetchall()
    return result


def controls_sql(store):
    with store._connection.session() as cursor:
        cursor.execute("SELECT * FROM operacional.alertad_v2_table_control WHERE store_kind='effects' ORDER BY table_name")
        return cursor.fetchall()


def rows_sqlite(store):
    return {name: [tuple(row) for row in store._connection.execute('SELECT * FROM ' + name + ' ORDER BY rowid')]
            for name in core.STORES['effects']['tables']}


def exercise(database, factory, *, check_contention=True, on_stage=None):
    stage = on_stage or (lambda value: None)
    require(DATABASE.fullmatch(database) is not None)
    journal = core.PostgresCaptureJournal(database, factory)
    stage('modelo_vazio')
    with journal._cursor(require_initialized=False) as cursor:
        for kind, spec in core.STORES.items():
            for name in spec['tables']:
                cursor.execute('SELECT 1 FROM operacional.alertad_v2_' + kind + '_' + name + ' LIMIT 1')
                require(cursor.fetchone() is None)
        for name in ('source_control', 'table_control'):
            cursor.execute('SELECT 1 FROM operacional.alertad_v2_' + name + ' LIMIT 1')
            require(cursor.fetchone() is None)
    journal.initialize_synthetic()
    sql = PostgresIntegratedEffects(database, factory)
    sql.initialize_synthetic()
    with tempfile.TemporaryDirectory(prefix='sentinel-v2-effects-reference-') as temporary:
        with IntegratedEffects(Path(temporary) / 'effects.db') as reference, SqliteCaptureJournal(Path(temporary) / 'capture.db') as ref_journal:
            def compare():
                require(rows_sql(sql) == rows_sqlite(reference))
            def apply(*events):
                rows = pending(*events)
                reference.apply(rows, now=NOW)
                sql.apply(rows, now=NOW)
                compare()
                return rows
            stage('protocolos_janelas_e_replay')
            apply(*(auth('protocol-' + str(code), account='protocol', code=code) for code in (4625, 4771, 4776)))
            require(sql.account('protocol')['failures_hour'] == 1)
            rows = apply(auth('order-a', seconds=-5), auth('order-b', seconds=-30), auth('order-c', seconds=-10))
            before = rows_sql(sql)
            reference.apply(rows, now=NOW)
            sql.apply(rows, now=NOW)
            compare()
            require(rows_sql(sql) == before)
            apply(auth('negotiation', account='negotiation', status='0x19'))
            require(sql.account('negotiation')['failures_total'] == 0)
            apply(auth('left-boundary', account='boundary', seconds=-3600),
                  auth('inside-boundary', account='boundary', seconds=-3599), auth('right-boundary', account='boundary'))
            require(sql.account('boundary')['failures_hour'] == 2)
            stage('bloqueio_atrasado_e_reconciliacao_diaria')
            apply(auth('lock-attempt', account='synthetic-lock', seconds=-5))
            apply(lock('late-lock', -10, 4740))
            apply(lock('same-instant-unlock', -10, 4767))
            require(sql.account('synthetic-lock')['locked'] == 0)
            apply(auth('blocked-attempt', account='blocked', substatus='0xC0000234'))
            stage('excecao_sem_suprimir_bloqueio')
            for store in (reference, sql):
                store.set_access_exceptions(['FoRtInEt'])
            apply(*(auth('except-' + str(n), account='Fortinet') for n in range(3)),
                  lock('except-lock', 0, 4740, account='Fortinet'))
            require([row['kind'] for row in sql.alerts() if row['account_id'] == 'Fortinet'] == ['locked'])
            stage('historico_escopo_e_quarentena')
            apply(lock('current-unlock', 0, 4767, account='history'), lock('old-lock', -90000, 4740, account='history'),
                  auth('old-auth', account='history', seconds=-90000), auth('brasilia-day', account='day', seconds=-12*3600))
            require(sql.account('history')['locked'] == 0)
            apply(Envelope('bad', NOW, '{"kind":"authentication"}'),
                  auth('future', account='future', seconds=1), Envelope('ignored', NOW, '{"kind":"ignored"}'))
            scope = SimpleNamespace(accounts={'bound': 'Synthetic bound'},
                resolve=lambda sid, name, domain, source: 'bound' if sid == 'synthetic-sid' else None)
            reference.scope = sql.scope = scope
            bound = auth('bound-event', identity_source='windows_xml', raw_target_sid='synthetic-sid')
            apply(bound, auth('outside-scope', identity_source='windows_xml', raw_target_sid='outside'))
            before = rows_sql(sql)
            scope.accounts = {'replacement': 'Synthetic replacement'}
            scope.resolve = lambda *args: 'replacement'
            apply(bound)
            require(rows_sql(sql) == before)
            require(sql.quarantine_count() == 2)
            stage('rollback_de_efeitos_e_conflito_de_evidencia')
            before, counters = rows_sql(sql), controls_sql(sql)
            with patch.object(sql, '_commit', side_effect=RuntimeError('synthetic pre-commit failure')):
                try:
                    sql.apply(pending(auth('rolled-back')), now=NOW)
                    raise AssertionError('injected failure accepted')
                except core.CaptureSQLError:
                    pass
            require(rows_sql(sql) == before and controls_sql(sql) == counters)
            conflict = auth('order-a', outcome='success', code=4624, seconds=-5)
            for store in (reference, sql):
                try:
                    store.apply(pending(conflict), now=NOW)
                    raise AssertionError('conflicting identity accepted')
                except EvidenceConflict:
                    pass
            compare()
            stage('tick_e_relogio_monotonico')
            later = NOW + timedelta(seconds=1)
            for store in (reference, sql):
                store.tick(now=later)
            compare()
            require(sql.account('boundary')['failures_hour'] == 1)
            for store in (reference, sql):
                try:
                    store.tick(now=NOW)
                    raise AssertionError('backwards clock accepted')
                except ValueError:
                    pass
            compare()
            stage('efeito_confirmado_antes_do_ack')
            events = tuple(auth('pipeline-' + str(n), account='pipeline', seconds=1) for n in range(3))
            batch = core.CaptureBatch('synthetic-pipeline', Lane.RECENT, None, core.Cursor('3', 'pipeline', 3), events)
            for captured in (ref_journal, journal):
                captured.append(batch)
            for captured, effects in ((ref_journal, reference), (journal, sql)):
                processor = EventProcessor(captured, effects)
                with patch.object(captured, 'acknowledge_processed', side_effect=RuntimeError('synthetic ack interruption')):
                    try:
                        processor.process_once(now=later)
                        raise AssertionError('ack interruption not observed')
                    except RuntimeError as error:
                        require(str(error) == 'synthetic ack interruption')
                require(captured.pending_counts()[Lane.RECENT] == 3)
                require(processor.process_once(now=later) == 3)
                require(captured.pending_counts()[Lane.RECENT] == 0)
            compare()
            stage('commit_incerto_e_replay')
            @contextmanager
            def uncertain_factory():
                with factory() as connection:
                    yield connection
                raise RuntimeError('synthetic lost effects receipt after commit')
            uncertain = PostgresIntegratedEffects(database, uncertain_factory)
            uncertain_rows = pending(auth('uncertain', account='uncertain', seconds=1))
            try:
                uncertain.apply(uncertain_rows, now=later)
                raise AssertionError('uncertain commit not reported')
            except core.CaptureSQLError as error:
                require(error.code == 'commit_incerto')
            reference.apply(uncertain_rows, now=later)
            before = rows_sql(sql)
            sql.apply(uncertain_rows, now=later)
            require(rows_sql(sql) == before)
            compare()
            if check_contention:
                stage('disputa_e_snapshot_entre_conexoes')
                before = rows_sql(sql)
                with sql._transaction():
                    try:
                        PostgresIntegratedEffects(database, factory).apply(pending(auth('busy', seconds=1)), now=later)
                        raise AssertionError('second effects writer acquired active lease')
                    except core.CaptureSQLBusy:
                        pass
                require(rows_sql(sql) == before)
                with sql._connection.session() as cursor:
                    query = 'SELECT failures_total FROM operacional.alertad_v2_effects_accounts WHERE account_id=%s'
                    cursor.execute(query, ('pipeline',))
                    old = cursor.fetchone()
                    live = pending(auth('snapshot-write', account='pipeline', seconds=1))
                    PostgresIntegratedEffects(database, factory).apply(live, now=later)
                    reference.apply(live, now=later)
                    cursor.execute(query, ('pipeline',))
                    require(cursor.fetchone() == old)
                compare()
            stage('lote_de_500_efeitos')
            bulk = pending(*(auth('bulk-' + str(number), account='bulk', seconds=1) for number in range(500)))
            reference.apply(bulk, now=later)
            started = monotonic()
            sql.apply(bulk, now=later)
            bulk_seconds = monotonic() - started
            compare()
            require(sql.account('bulk')['failures_hour'] == 500)
            require(all(row['channel'] == 'internal' and row['status'] == 'pending' for row in sql.outbox()))
            stage('outras_tabelas_preservadas')
            with journal._cursor() as cursor:
                for kind in ('directory', 'commands'):
                    for name in core.STORES[kind]['tables']:
                        cursor.execute('SELECT 1 FROM operacional.alertad_v2_' + kind + '_' + name + ' LIMIT 1')
                        require(cursor.fetchone() is None)
            sql.close()
    return dict(regras_e_doze_tabelas_conferem_com_referencia_sqlite=True,
        protocolos_janela_e_dia_brasilia_preservados=True, replay_sem_duplicar_alertas_ou_contagens=True,
        bloqueio_atrasado_e_desbloqueio_reconciliados=True, excecao_nao_suprime_bloqueio=True,
        escopo_original_e_quarentena_preservados=True, rollback_inclui_contadores_internos=True,
        ack_apos_efeito_e_replay_apos_interrupcao_conferidos=True, commit_incerto_sem_duplicacao=True,
        disputa_e_snapshot_postgresql_conferidos=check_contention, outbox_somente_interno=True,
        lote_de_500_efeitos_conferido=True, duracao_lote_de_500_efeitos_segundos=round(bulk_seconds, 3),
        diretorio_e_mailbox_preservados=True)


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
        result.update(modo='ensaio_efeitos_integrados_alertad_v2_sql_isolado', banco_isolado=args.database,
            dados_sinteticos_somente_no_novo_isolado=True, referencia_sqlite_somente_temporaria=True,
            backend_producao_alterado=False, workers_v1_v2_alterados=False, fontes_reais_v2_acessadas=False,
            ad_consultado=False, envios_externos_executados=False, runtime_completo_e_ativacao_pendentes=True,
            contas_payloads_bookmarks_tokens_e_segredos_exportados=False)
        print(json.dumps(result, indent=2))
        return 0
    except Exception as error:
        print(json.dumps(dict(modo='ensaio_efeitos_v2_nao_confirmado', etapa=stage[0],
            codigo=error.code if isinstance(error, core.CaptureSQLError) else 'nao_confirmado',
            sqlstate=error.sqlstate if isinstance(error, core.CaptureSQLError) else None,
            backend_producao_alterado=False, orientacao='Preserve os isolados; envie o retorno sem repetir automaticamente.')))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
