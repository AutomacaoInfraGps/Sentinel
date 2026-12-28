"""Synthetic journal parity and rollback checks, only in a new V2 core isolate."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from time import monotonic
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from services.alertad_v2_capture_sql import (
    PostgresCaptureJournal, CaptureSQLError, DATABASE, table,
    CaptureBatch, Cursor, Envelope, Lane, CheckpointConflict, EvidenceConflict,
)
from services.alertad_v2_schema import STORES


def require(condition):
    if not condition:
        raise ValueError('nucleo_v2_nao_confirmado')


def batch(numbers, *, lane=Lane.RECENT, expected=None):
    events = tuple(Envelope('synthetic-' + str(n), datetime(2026, 12, 28, tzinfo=timezone.utc),
                            '{"synthetic":"é雪\\n\\t"}') for n in numbers)
    sequence = (expected.sequence if expected else 0) + len(events)
    return CaptureBatch('synthetic-source', lane, expected, Cursor('position-' + str(sequence), 'synthetic-generation', sequence), events)


def state(journal):
    result = {}
    with journal._cursor() as cursor:
        for name in STORES['capture']['tables']:
            cursor.execute('SELECT * FROM ' + table(name) + ' ORDER BY source_order')
            result[name] = cursor.fetchall()
        cursor.execute('SELECT * FROM operacional.alertad_v2_table_control ORDER BY store_kind,table_name')
        result['table_control'] = cursor.fetchall()
        cursor.execute('SELECT * FROM operacional.alertad_v2_source_control ORDER BY store_kind')
        result['source_control'] = cursor.fetchall()
    return result


def exercise(database, factory, *, check_contention=True, on_stage=None):
    stage = on_stage or (lambda value: None)
    stage('template_vazio')
    journal = PostgresCaptureJournal(database, factory)
    # Prove the template is empty before committing any synthetic fixture.
    with journal._cursor(require_initialized=False) as cursor:
        for kind, spec in STORES.items():
            for name in spec['tables']:
                cursor.execute('SELECT 1 FROM operacional.alertad_v2_' + kind + '_' + name + ' LIMIT 1')
                require(cursor.fetchone() is None)
        for control in ('source_control', 'table_control'):
            cursor.execute('SELECT 1 FROM operacional.alertad_v2_' + control + ' LIMIT 1')
            require(cursor.fetchone() is None)
    stage('inicializacao_sintetica')
    journal.initialize_synthetic()
    # The imported allocator may legitimately exceed max(ingress_id).
    with journal._cursor(write=True) as cursor:
        cursor.execute("UPDATE operacional.alertad_v2_source_control SET autoincrement_highwater=10000 WHERE store_kind='capture'")
    stage('captura_e_replay')
    recovery = batch([1, 2], lane=Lane.RECOVERY)
    require(journal.append(recovery).inserted == 2)
    before = state(journal)
    require(journal.append(recovery).replayed_receipt)
    require(state(journal) == before)
    stage('prioridade_e_contadores')
    recent = batch([2, 3])
    require(journal.append(recent).inserted == 1)
    require(journal.pending_counts() == {Lane.RECENT: 2, Lane.RECOVERY: 1})
    require([item.envelope.event_key for item in journal.pending(Lane.RECENT)] == ['synthetic-2', 'synthetic-3'])
    require([row[1] for row in state(journal)['capture_events']] == [10001, 10002, 10004])
    stage('conflitos_de_checkpoint_e_evidencia')
    before = state(journal)
    try:
        journal.append(batch([4]))
        raise AssertionError('stale checkpoint accepted')
    except CheckpointConflict:
        require(state(journal) == before)
    changed = Envelope('synthetic-2', datetime(2026, 12, 28, tzinfo=timezone.utc), '{"changed":true}')
    conflict = CaptureBatch('synthetic-source', Lane.RECENT, recent.next_cursor,
                            Cursor('different-position', 'synthetic-generation', 3), (changed,))
    try:
        journal.append(conflict)
        raise AssertionError('conflicting evidence accepted')
    except EvidenceConflict:
        require(state(journal) == before)
    stage('rollback_intermediario')
    next_batch = batch([4], expected=recent.next_cursor)
    save = journal._save_checkpoint
    def fail_after_checkpoint(*args):
        save(*args)
        raise RuntimeError('synthetic failure before commit')
    with patch.object(journal, '_save_checkpoint', side_effect=fail_after_checkpoint):
        try:
            journal.append(next_batch)
            raise AssertionError('injected failure not observed')
        except CaptureSQLError:
            pass
    require(state(journal) == before)
    stage('ack_atomico')
    try:
        journal.acknowledge_processed(['synthetic-2', 'unknown'])
        raise AssertionError('partial acknowledgement accepted')
    except ValueError:
        require(state(journal) == before)
    journal.acknowledge_processed(['synthetic-2'])
    before = state(journal)
    journal.acknowledge_processed(['synthetic-2'])
    require(state(journal) == before)
    require(journal.pending_counts() == {Lane.RECENT: 1, Lane.RECOVERY: 1})
    require(journal.append(batch([2], expected=recent.next_cursor)).inserted == 0)
    require(journal.pending_counts() == {Lane.RECENT: 1, Lane.RECOVERY: 1})
    stage('recibo_incerto_apos_commit')
    @contextmanager
    def uncertain_factory():
        with factory() as connection:
            yield connection
        raise RuntimeError('synthetic lost acknowledgement after commit')
    uncertain = PostgresCaptureJournal(database, uncertain_factory)
    committed_batch = batch([6], lane=Lane.RECOVERY, expected=recovery.next_cursor)
    try:
        uncertain.append(committed_batch)
        raise AssertionError('uncertain commit not reported')
    except CaptureSQLError as error:
        require(error.code == 'commit_incerto')
    before = state(journal)
    require(journal.append(committed_batch).replayed_receipt)
    require(state(journal) == before)
    if check_contention:
        stage('disputa_entre_conexoes')
        with journal._cursor(write=True):
            try:
                journal.append(batch([5], lane=Lane.RECOVERY, expected=committed_batch.next_cursor))
                raise AssertionError('second writer acquired active capture lease')
            except CaptureSQLError as error:
                require(error.code == 'ocupado')
    stage('reabertura_e_preservacao')
    reopened = PostgresCaptureJournal(database, factory)
    require(reopened.pending_counts() == journal.pending_counts())
    before = state(journal)
    try:
        reopened.initialize_synthetic()
        raise AssertionError('reinitialization accepted')
    except CaptureSQLError as error:
        require(error.code == 'destino_nao_vazio' and state(journal) == before)
    stage('lote_maximo_500_eventos')
    bulk = batch(range(100, 600), expected=journal.checkpoint('synthetic-source', Lane.RECENT))
    started = monotonic()
    require(journal.append(bulk).inserted == 500)
    bulk_seconds = monotonic() - started
    require(len(journal.pending(Lane.RECENT, limit=500)) == 500)
    stage('preservacao_das_outras_tabelas')
    with journal._cursor() as cursor:
        for kind in ('effects', 'directory', 'commands'):
            for name in STORES[kind]['tables']:
                cursor.execute('SELECT 1 FROM operacional.alertad_v2_' + kind + '_' + name + ' LIMIT 1')
                require(cursor.fetchone() is None)
    return dict(eventos_checkpoint_e_contadores_atomicos=True, replay_sem_duplicacao=True,
                prioridade_recent_sobre_recovery=True, contador_importado_acima_do_max_preservado=True,
                falha_intermediaria_reverte_estado_integral=True, ack_atomico_e_idempotente=True,
                commit_incerto_resolvido_por_replay_sem_duplicar=True,
                lote_maximo_de_500_eventos_conferido=True,
                duracao_lote_maximo_segundos=round(bulk_seconds, 3),
                evento_concluido_nao_reenfileirado=True, reabertura_e_recarga_recusada_conferidas=True,
                disputa_entre_conexoes_conferida=check_contention, outras_tabelas_preservadas=True)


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
        result.update(modo='ensaio_nucleo_captura_alertad_v2_sql_isolado', banco_isolado=args.database,
                      dados_sinteticos_somente_no_novo_isolado=True, backend_producao_alterado=False,
                      workers_v1_v2_alterados=False, fontes_reais_v2_acessadas=False,
                      ad_consultado=False, envios_executados=False, runtime_completo_e_ativacao_pendentes=True,
                      contas_payloads_bookmarks_tokens_e_segredos_exportados=False)
        print(json.dumps(result, indent=2))
        return 0
    except Exception as error:
        print(json.dumps(dict(modo='ensaio_nucleo_captura_v2_nao_confirmado', etapa=stage[0],
            codigo=error.code if isinstance(error, CaptureSQLError) else 'nao_confirmado',
            backend_producao_alterado=False, orientacao='Preserve o novo isolado; envie o retorno sem repetir automaticamente.')))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
