"""Recovery and resumable retention on a copy of the approved synthetic core."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from services.alertad_v2_capture_sql import PostgresCaptureJournal, CaptureSQLError, CaptureSQLBusy, CaptureBatch, Cursor, Envelope, Lane, table
from services.alertad_v2_recovery_sql import PostgresRecoveryPersistence
from services.alertad_v2_retention_sql import PostgresRetentionManager, PROGRESS, DETAILS, PRUNED_PAYLOAD
from services.alertad_v2.src.alertad_v2.capture import BatchCollector
from services.alertad_v2.src.alertad_v2.recovery import RecoveryController
from services.alertad_v2.src.alertad_v2.simulated import SimulatedLog
from services.alertad_v2_schema import STORES
from scripts.database.rehearse_alertad_v2_capture_core import state, require

DATABASE = re.compile(r'sentinel_alertad_v2_recovery_[0-9]{8}_[0-9]{6}_[0-9]{3}')
NOW = datetime(2027, 1, 10, 12, tzinfo=timezone.utc)


def event(key, *, age=10):
    return Envelope(key, NOW - timedelta(days=age), '{"synthetic":"é雪"}')


def controller(journal, log, source):
    return RecoveryController(journal, log, source_name=source, batch_size=1,
                              persistence=PostgresRecoveryPersistence(journal))


def extra_state(journal):
    result = state(journal)
    with journal._cursor() as cursor:
        cursor.execute('SELECT * FROM ' + DETAILS + ' ORDER BY source_order')
        result['details'] = cursor.fetchall()
        cursor.execute('SELECT * FROM ' + PROGRESS + ' ORDER BY id')
        result['retention_progress'] = cursor.fetchall()
    return result


def other_tables(journal):
    result = {}
    with journal._cursor() as cursor:
        for kind in ('effects', 'directory', 'commands'):
            for name in STORES[kind]['tables']:
                if kind == 'effects' and name == 'event_details':
                    continue
                cursor.execute('SELECT * FROM operacional.alertad_v2_' + kind + '_' + name + ' ORDER BY source_order')
                result[(kind, name)] = cursor.fetchall()
    return result


def exercise(database, factory, *, check_contention=True, on_stage=None):
    stage = on_stage or (lambda value: None)
    require(DATABASE.fullmatch(database) is not None)
    journal = PostgresCaptureJournal(database, factory)
    stage('preflight_copia_sintetica')
    with journal._cursor() as cursor:
        cursor.execute('SELECT 1 FROM ' + PROGRESS + ' LIMIT 1')
        require(cursor.fetchone() is None)
        cursor.execute('SELECT 1 FROM ' + table('capture_streams') + ' LIMIT 1')
        require(cursor.fetchone() is None)
    preserved = other_tables(journal)
    require(all(not rows for rows in preserved.values()))
    stage('plano_e_seed_atomicos')
    log = SimulatedLog([event('recovery-a'), event('recovery-b')])
    first = controller(journal, log, 'synthetic-recovery')
    before = state(journal)
    add = first.persistence.add
    def fail_seed(*args):
        add(*args)
        if args[2] == Lane.RECENT:
            raise RuntimeError('synthetic failure after recent checkpoint seed')
    with patch.object(first.persistence, 'add', side_effect=fail_seed):
        try:
            first.resume()
            raise AssertionError('split rollback not observed')
        except CaptureSQLError:
            pass
    require(state(journal) == before)
    first.resume()
    log.extend([event('recovery-c'), event('recovery-d')])
    first.step()
    stage('reinicio_e_pivot_sem_pular_eventos')
    restarted = controller(PostgresCaptureJournal(database, factory), log, 'synthetic-recovery')
    restarted.resume()
    log.extend([event('recovery-e', age=0)])
    for _ in range(10):
        restarted.step()
    require(restarted.coverage()['source_contiguous'])
    require(len(restarted.streams(active_only=True)) == 1)
    keys = {row[2] for row in state(journal)['capture_events']}
    require({f'recovery-{letter}' for letter in 'abcde'} <= keys)
    stage('lacunas_e_mudanca_de_geracao')
    lost = SimulatedLog([event('gap-' + str(n)) for n in range(10)])
    gaps = controller(journal, lost, 'synthetic-gap')
    gaps.resume()
    lost.evict_before(8)
    lost.extend([event('gap-recent', age=0)])
    result = gaps.step()
    require(result['recent'].receipt.inserted == 1 and result['recovery'].status == 'coverage_gap')
    for _ in range(8):
        gaps.step()
    require(gaps.coverage()['gaps'] == 1 and not gaps.coverage()['source_contiguous'])
    lost.reset([event('gap-new-generation')])
    changed = controller(journal, lost, 'synthetic-gap')
    changed.resume()
    for _ in range(3):
        changed.step()
    require(changed.coverage()['gaps'] > 1 and not changed.coverage()['source_contiguous'])
    stage('lote_em_memoria_apos_disputa')
    if check_contention:
        source = SimulatedLog([event('busy-after-read')])
        port = source.open_range(generation=source.generation, through=None)
        collector = BatchCollector(journal, port, source_name='synthetic-busy', lane=Lane.RECENT, max_events=1)
        with journal._cursor(write=True):
            require(collector.collect_once().status == 'database_busy')
        confirmed = collector.collect_once()
        require(confirmed.status == 'captured' and confirmed.pages_read == 0 and confirmed.receipt.inserted == 1)
    stage('fixtures_de_retencao')
    fixture = (event('retention-done-old'), event('retention-pending-old'), event('retention-done-recent', age=0))
    journal.append(CaptureBatch('synthetic-retention', Lane.RECENT, None, Cursor('3', 'retention-generation', 3), fixture))
    journal.acknowledge_processed(['retention-done-old', 'retention-done-recent'])
    with journal._cursor(write=True) as cursor:
        for number, kind, age in ((77, 'authentication', 10), (78, 'authentication', 0), (79, 'lockout', 10)):
            cursor.execute('INSERT INTO ' + DETAILS + ' VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                (number, 'retention-detail-' + str(number), 'synthetic-account', kind,
                 (NOW - timedelta(days=age)).isoformat(), 4625, 'synthetic', '{}', '2027-01-10', 0, 0))
    stage('rollback_de_retencao_e_orcamento')
    before = extra_state(journal)
    slow = iter((0, 2))
    budget = PostgresRetentionManager(journal, budget_seconds=1, clock=lambda: next(slow))
    require(budget.step(now=NOW, free_bytes=1024**3, force=True)['status'] == 'time_budget')
    require(extra_state(journal) == before)
    failing = PostgresRetentionManager(journal, budget_seconds=1)
    delete = failing._details_batch
    def fail_after_delete(*args):
        delete(*args)
        raise RuntimeError('synthetic failure after details deletion')
    with patch.object(failing, '_details_batch', side_effect=fail_after_delete):
        require(failing.step(now=NOW, free_bytes=1024**3, force=True)['status'] == 'failed')
    require(extra_state(journal) == before)
    if check_contention:
        with journal._cursor(write=True):
            busy = PostgresRetentionManager(journal)
            require(busy.step(now=NOW, free_bytes=1024**3, force=True)['status'] == 'database_busy')
        require(extra_state(journal) == before)
    stage('progresso_persistido_e_limite_de_snapshot')
    @contextmanager
    def uncertain_factory():
        with factory() as connection:
            yield connection
        raise RuntimeError('synthetic lost retention acknowledgement after commit')
    uncertain = PostgresRetentionManager(PostgresCaptureJournal(database, uncertain_factory), budget_seconds=1)
    require(uncertain.step(now=NOW, free_bytes=1024**3, force=True)['status'] == 'confirmation_pending')
    manager = PostgresRetentionManager(journal)
    with journal._cursor() as cursor:
        result = manager._load(cursor)
    require(result['raw_cursor'] > 0 and not result['raw_done'])
    previous_cursor = result['raw_cursor']
    late = event('retention-late-done')
    current = journal.checkpoint('synthetic-retention', Lane.RECENT)
    journal.append(CaptureBatch('synthetic-retention', Lane.RECENT, current,
                               Cursor('4', 'retention-generation', 4), (late,)))
    journal.acknowledge_processed([late.event_key])
    before_resume = extra_state(journal)
    resumed = PostgresRetentionManager(PostgresCaptureJournal(database, factory), batch_size=manager.batch_size)
    for _ in range(1000):
        result = resumed.step(now=NOW, free_bytes=1024**3, force=True)
        if result['status'] == 'sweep_complete':
            break
        require(result['status'] in {'running', 'time_budget', 'database_busy'})
        if result['status'] == 'running':
            require(result['raw_cursor'] >= previous_cursor)
    require(result['status'] == 'sweep_complete')
    after = extra_state(journal)
    records = {row[2]: row for row in after['capture_events']}
    require(records['retention-done-old'][4] == PRUNED_PAYLOAD)
    for key in ('retention-pending-old', 'retention-done-recent', 'retention-late-done'):
        require(records[key][4] != PRUNED_PAYLOAD)
    for key, rows in before_resume.items():
        if key not in {'capture_events', 'details', 'retention_progress'}:
            require(after[key] == rows)
    require([(row[:4], row[5:]) for row in before_resume['capture_events']] ==
            [(row[:4], row[5:]) for row in after['capture_events']])
    require([row[0] for row in after['details']] == [78, 79])
    require(other_tables(journal) == preserved)
    return dict(plano_e_checkpoint_seed_atomicos=True, reinicio_sem_pular_recentes=True,
                lacunas_e_geracoes_sem_falsa_continuidade=True, lote_pendente_preservado_apos_disputa=check_contention,
                rollback_de_retencao_e_progresso_conferido=True, limite_de_tempo_reverte_lote=True,
                recibo_incerto_de_retencao_reconciliado_por_sql=True,
                retomada_do_cursor_sql_conferida=True, limite_superior_do_sweep_preservado=True,
                payload_pendente_e_identidades_preservados=True, somente_detalhes_auth_antigos_excluidos=True,
                bloqueios_alertas_e_outras_tabelas_preservados=True)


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
        result.update(modo='ensaio_recuperacao_e_retencao_alertad_v2_sql_isolado', banco_isolado=args.database,
            dados_sinteticos_somente_na_nova_copia=True, backend_producao_alterado=False,
            workers_v1_v2_alterados=False, fontes_reais_v2_acessadas=False, ad_consultado=False,
            envios_executados=False, runtime_completo_e_ativacao_pendentes=True,
            contas_payloads_bookmarks_tokens_e_segredos_exportados=False)
        print(json.dumps(result, indent=2))
        return 0
    except Exception as error:
        print(json.dumps(dict(modo='ensaio_recuperacao_retencao_v2_nao_confirmado', etapa=stage[0],
            codigo=error.code if isinstance(error, CaptureSQLError) else 'nao_confirmado',
            backend_producao_alterado=False, orientacao='Preserve os isolados; envie somente o retorno sem repetir automaticamente.')))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
