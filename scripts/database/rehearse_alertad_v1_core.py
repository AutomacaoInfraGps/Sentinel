"""Synthetic native V1 core proof; no SQLite, AD, mailbox or notification client."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.rehearse_alertad_v1 import model_empty, require
from services.alertad_v1_sql_core import IsolatedV1Core, CoreError, DATABASE
from services.alertad_v1.src.alertad.contracts import (
    CheckpointAdvance, EventCheckpoint, OperationalOccurrence, OccurrenceCategory)
from services.alertad_v1.src.alertad.parsing import parse_windows_event
from services.alertad_v1.src.alertad.persistence import CheckpointConflictError, DeliveryConflictError


def seed(database, factory):
    db = factory(read_only=False)
    try:
        with db.cursor() as cursor:
            cursor.execute('SELECT current_database(),current_user,inet_server_port()')
            require(cursor.fetchone() == (database, 'sentinel_collector', 5433))
            model_empty(cursor)
            cursor.execute('INSERT INTO operacional.alertad_v1_state '
                           '(id,source_schema,occurrence_highwater,next_source_order) VALUES (1,7,41,1)')
            cursor.execute("INSERT INTO operacional.alertad_v1_runtime_metadata "
                           "(source_order,key,value) VALUES (0,'database_mode','production')")
        db.commit()
    finally:
        try:
            db.rollback()
        finally:
            db.close()


def exercise(database, factory):
    require(isinstance(database, str) and DATABASE.fullmatch(database) is not None)
    seed(database, factory)
    stores = [IsolatedV1Core(database, connection_factory=factory) for _ in range(2)]
    store = stores[0]
    fixture = ROOT / 'services/alertad_v1/tests/fixtures/event_4732.xml'
    event = parse_windows_event(fixture.read_text(encoding='utf-8'))
    now = datetime.now(timezone.utc) + timedelta(seconds=1)
    first = EventCheckpoint('ForwardedEvents', 'synthetic-bookmark-1', 'synthetic-generation', 1)
    second = EventCheckpoint('ForwardedEvents', 'synthetic-bookmark-2', 'synthetic-generation', 2)
    require(store.add_event(event, checkpoint_advance=CheckpointAdvance(None, first)))
    require(not store.add_event(event) and store.event_count() == 1)
    require(len(store.pending_deliveries(now=now)) == 2)
    require(store.get_checkpoint('ForwardedEvents') == first)
    require(store.get_event_snapshot(event.event_key).complete)

    def checkpoint(index):
        try:
            stores[index].advance_checkpoint(CheckpointAdvance(first, second))
            return True
        except CheckpointConflictError:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        require(sorted(pool.map(checkpoint, range(2))) == [False, True])

    duplicate = replace(event, event_record_id=event.event_record_id + 1000)
    with ThreadPoolExecutor(max_workers=2) as pool:
        inserted = list(pool.map(lambda index: stores[index].add_event(duplicate, channels=('teams',)), range(2)))
    require(sorted(inserted) == [False, True] and store.event_count() == 2)

    rejected = replace(event, event_record_id=event.event_record_id + 2000)
    try:
        store.add_event(rejected, checkpoint_advance=CheckpointAdvance(None, first))
    except CheckpointConflictError:
        pass
    else:
        require(False)
    require(store.event_count() == 2 and store.get_event_snapshot(rejected.event_key) is None)
    require(store.get_checkpoint('ForwardedEvents') == second)

    delivery = next(row for row in store.pending_deliveries(now=now)
                    if row.event_key == event.event_key and row.channel == 'teams')
    def claim(index):
        return stores[index].claim_delivery_attempt(delivery, started_at_utc=now,
                                                    uncertainty_retry_at_utc=now + timedelta(minutes=1))
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = [row for row in pool.map(claim, range(2)) if row is not None]
    require(len(claims) == 1 and claims[0].attempts == 1)
    claimed = claims[0]
    try:
        store.complete_delivery_attempt(claimed.event_key, claimed.channel, attempt_number=1,
                                        success=True, claim_token='synthetic-wrong-token')
    except DeliveryConflictError:
        pass
    else:
        require(False)
    done = store.complete_delivery_attempt(claimed.event_key, claimed.channel, attempt_number=1,
                                           success=True, claim_token=claimed.claim_token)
    require(done.status == 'sent')
    require(not store.add_event(event))
    require(not any(row.event_key == event.event_key and row.channel == 'teams'
                    for row in store.pending_deliveries(now=now)))

    occurrence = OperationalOccurrence(OccurrenceCategory.PERMANENT_DELIVERY_ERROR,
        'synthetic-core', 'synthetic_exhausted', 'synthetic-terminal-1', now)
    for attempt in range(1, 7):
        pending = next(row for row in store.pending_deliveries(now=now)
                       if row.event_key == event.event_key and row.channel == 'email')
        claimed = store.claim_delivery_attempt(pending, started_at_utc=now,
                                               uncertainty_retry_at_utc=now + timedelta(seconds=30))
        require(claimed is not None and claimed.attempts == attempt)
        done = store.complete_delivery_attempt(claimed.event_key, claimed.channel,
            attempt_number=attempt, success=False, retryable=True, error='synthetic failure',
            next_attempt_at_utc=now + timedelta(seconds=1), claim_token=claimed.claim_token,
            terminal_occurrence=occurrence if attempt == 6 else None)
        require(done.status == ('failed' if attempt == 6 else 'pending'))
        now += timedelta(seconds=2)
    require(store.occurrence_count() == 1 and not store.record_occurrence(occurrence))
    require(len(store.list_occurrences()) == 1)
    require(store.resolve_occurrence(store.list_occurrences()[0].occurrence_id))
    require(store.list_occurrences() == [])

    uncertain = next(row for row in store.pending_deliveries(now=now) if row.event_key == duplicate.event_key)
    claimed = store.claim_delivery_attempt(uncertain, started_at_utc=now,
                                           uncertainty_retry_at_utc=now + timedelta(seconds=30))
    # No external executor exists in this fresh isolated DB. All competing threads joined.
    require(store.recover_abandoned_claims() == 1)
    require(not any(row.event_key == duplicate.event_key for row in store.pending_deliveries(now=now)))
    now += timedelta(seconds=31)
    for attempt in range(2, 7):
        pending = next(row for row in store.pending_deliveries(now=now) if row.event_key == duplicate.event_key)
        claimed = store.claim_delivery_attempt(pending, started_at_utc=now,
                                               uncertainty_retry_at_utc=now + timedelta(seconds=30))
        require(claimed is not None and claimed.attempts == attempt)
        require(store.abandon_delivery_claim(claimed))
        now += timedelta(seconds=31)
    terminal = replace(occurrence, fingerprint='synthetic-terminal-2')
    require(store.finalize_exhausted_uncertain(claimed, terminal).status == 'failed')
    require(store.claim_delivery_attempt(claimed, started_at_utc=now,
                                         uncertainty_retry_at_utc=now + timedelta(seconds=30)) is None)
    require(store.occurrence_count() == 2 and store.event_count() == 2)
    require([row.occurrence_id for row in store.list_occurrences(open_only=False)] == [42, 44])
    return {'deduplicacao_e_snapshot_conferidos': True,
            'checkpoint_cas_entre_conexoes_conferido': True,
            'evento_e_checkpoint_revertidos_juntos': True,
            'admissao_concorrente_sem_duplicacao': True,
            'claim_exclusivo_entre_conexoes_conferido': True,
            'token_incorreto_nao_conclui_tentativa': True,
            'entrega_sent_nao_reenfileirada': True,
            'limite_de_seis_tentativas_e_ocorrencia_atomica': True,
            'recuperacao_preserva_prazo_e_resultado_incerto': True,
            'finalizacao_incerta_e_resolucao_conferidas': True,
            'contador_alto_e_conflito_sem_reutilizacao_conferidos': True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True)
    args = parser.parse_args(argv)
    try:
        require(DATABASE.fullmatch(args.database) is not None)
        from scripts.database.postgresql_backup import runtime_guard
        from services.operational_postgres_credentials import read_collector_password
        import psycopg
        runtime_guard()
        password = read_collector_password()
        def factory(*, read_only):
            return psycopg.connect(host='127.0.0.1', port=5433, dbname=args.database,
                user='sentinel_collector', password=password, autocommit=False, connect_timeout=5,
                options='-c search_path=pg_catalog -c timezone=UTC')
        report = exercise(args.database, factory)
    except Exception as error:
        print(json.dumps({'modo': 'ensaio_nucleo_alertad_v1_nao_confirmado',
            'etapa': 'nucleo_sql_isolado', 'codigo': error.code if isinstance(error, CoreError) else 'dados_ou_sql_nao_confirmados',
            'backend_alterado': False, 'workers_alterados': False,
            'orientacao': 'Preserve os dois bancos isolados; nao repetir automaticamente.'}))
        return 1
    report.update(modo='ensaio_nucleo_alertad_v1_sql_isolado', banco_isolado=args.database,
        dados_sinteticos_confirmados_somente_no_isolado=True,
        commit_dados_sinteticos_executado=True, permissoes_collector_exercitadas=True,
        backend_alterado=False, workers_alterados=False, sqlite_acessado=False,
        ad_consultado=False, envios_reais_executados=False, v2_acessado=False,
        nucleo_nao_equivale_a_runtime_completo=True,
        contas_textos_bookmarks_tokens_e_segredos_exportados=False)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
