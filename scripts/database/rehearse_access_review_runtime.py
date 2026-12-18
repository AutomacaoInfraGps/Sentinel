"""Exercise the existing queue/history rules against SQL using synthetic records only."""

import json
from pathlib import Path
from queue import Full
import re
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database import rehearse_access_review_history as rehearsal
from services import access_review_history_repository as repository
from services.access_review_history_session import AccessReviewSession, sql_job_store


def exercise(root, factory, validator, progress=None):
    from services.access_review_v1 import notifications
    from services.access_review_v1.errors import MonthlyPriorityError, ReviewBusyError

    progress = progress if progress is not None else {}
    store = sql_job_store(root, connection_factory=factory, identity_validator=validator)

    def session():
        return AccessReviewSession(connection_factory=factory, identity_validator=validator)

    def job(identifier, *, status='queued', monthly=False):
        return {'id': identifier, 'kind': 'revisao_acessos', 'created_at': 1797595200.0,
                'status': status, 'meta': {'mode': 'completa', 'audits': ['windows'], 'events': [],
                    'attribution': {'trigger': 'monthly', 'requester': None} if monthly else
                                   {'trigger': 'manual', 'requester': 'synthetic-requester'}}}

    progress['stage'] = 'rollback_admissao_sintetica'
    with session() as first:
        first.execute('BEGIN IMMEDIATE')
        value = job('rollback-probe')
        first.execute('INSERT INTO jobs VALUES (?,?,?,?)',
                      (value['id'], value['created_at'], value['status'], json.dumps(value)))
        first.rollback()
    first.close()
    rehearsal.require(store.get('rollback-probe') is None)

    progress['stage'] = 'disputa_conexoes_sinteticas'
    with session() as first:
        first.execute('BEGIN IMMEDIATE')
        second = session()
        try:
            try:
                second.execute('BEGIN IMMEDIATE')
            except repository.AccessReviewHistoryError as error:
                rehearsal.require(error.code == 'conflito')
            else:
                raise repository.AccessReviewHistoryError('conflito')
        finally:
            second.close()

    progress['stage'] = 'fifo_capacidade_exclusividade'
    # Fixed ordinary date avoids the real monthly priority window.
    with patch('services.access_review_v1.persistence.time.time', return_value=1797595200.0):
        one, two = job('fifo-one'), job('fifo-two')
        rehearsal.require(store.enqueue(one) == 1)
        rehearsal.require(store.enqueue(two) == 2)
        rehearsal.require(store.next_pending()['id'] == 'fifo-one')
        try:
            store.enqueue(job('capacity-probe'), limit=2)
        except Full:
            pass
        else:
            raise repository.AccessReviewHistoryError('conflito')
        try:
            store.claim(job('monthly-busy', status='running', monthly=True))
        except ReviewBusyError:
            pass
        else:
            raise repository.AccessReviewHistoryError('conflito')
        rehearsal.require(store.get('capacity-probe') is None)
        for value in (one, two):
            value['status'] = 'completed'
            value['result'] = {'success': False, 'outcome': 'warning'}
            store.save(value)
        rehearsal.require(store.pending_count() == 0)
        rehearsal.require(store.get('fifo-one')['result']['success'] is False)

    progress['stage'] = 'prioridade_mensal_e_pad_sem_pid'
    # 2026-12-01 05:00 Brasilia, inside the monthly priority window.
    from datetime import datetime
    timestamp = datetime.fromisoformat('2026-12-01T05:00:00-03:00').timestamp()
    with patch('services.access_review_v1.persistence.time.time', return_value=timestamp):
        rehearsal.require(store.manual_policy()['blocked'] is True)
        try:
            store.enqueue(job('monthly-priority-probe'), exclusive=True)
        except MonthlyPriorityError:
            pass
        else:
            raise repository.AccessReviewHistoryError('conflito')
        monthly = job('monthly-probe', status='running', monthly=True)
        monthly['meta']['_automate'] = {'state': 'dispatched'}  # no PID: do not infer death
        rehearsal.require(store.claim(monthly) is True)
        store.interrupt_running()
        rehearsal.require(store.active()['id'] == 'monthly-probe')
        rehearsal.require(store.refresh('monthly-probe')['status'] == 'running')
        # Only replace the filesystem stop-result reader; exercise the actual
        # compare-state/update rule without creating production cancellation files.
        stopped = {'success': False, 'outcome': 'cancelled', 'code': 'REVIEW_CANCELLED',
                   'message': 'Synthetic cancellation'}
        with patch('services.access_review_v1.watchdog.stop_result', return_value=stopped):
            rehearsal.require(store.cancel_pending_automate('monthly-probe') is True)
            rehearsal.require(store.cancel_pending_automate('monthly-probe') is False)
        rehearsal.require(store.get('monthly-probe')['result']['code'] == 'REVIEW_CANCELLED')

    progress['stage'] = 'recuperacao_job_interno'
    # A regular in-process job can be marked interrupted; PAD without proof stays running.
    with patch('services.access_review_v1.persistence.time.time', return_value=1797595200.0):
        interrupted = job('interrupted-probe', status='running')
        rehearsal.require(store.claim(interrupted) is True)
        store.interrupt_running()
        rehearsal.require(store.get('interrupted-probe')['status'] == 'failed')

    progress['stage'] = 'historico_idempotente_e_sino'
    stamp = '2026-12-18T12:00:00+00:00'
    payload = {'execucao_id': 'fifo-one', 'origem': 'automacao-auditoria', 'status': 'FALHA',
        'severidade': 'aviso', 'titulo': 'Synthetic review', 'mensagem': 'Synthetic warning', 'data': stamp,
        'resumo': {'executado_em': stamp, 'somente_montagem': False, 'navegador_compartilhado': False,
            'documentos_validos': False, 'prints_removidos': 0,
            'attribution': {'trigger': 'manual', 'requester': 'synthetic-requester'},
            'auditorias': [{'id': 'windows', 'nome': 'Synthetic Windows', 'status': 'FALHA',
                           'tentativas': 1, 'inicio': stamp, 'fim': stamp, 'failure_stage': 'collection'}]}}
    with patch.object(notifications, '_connect', side_effect=lambda path: session()):
        rehearsal.require(notifications.store_audit_execution(payload, path=root / 'executions.sqlite3')[1] is True)
        duplicate = dict(payload, mensagem='Duplicate must not replace first event')
        rehearsal.require(notifications.store_audit_execution(duplicate, path=root / 'executions.sqlite3')[1] is False)
        notices = notifications.load_access_review_notifications(authorized=True, path=root / 'executions.sqlite3')
        rehearsal.require(len(notices) == 1 and notices[0]['id'] == 'auditoria:fifo-one')
        rehearsal.require(notices[0]['severity'] == 'warning')
    progress['stage'] = 'remocao_logica_sintetica'
    with store.connect() as db:
        raw = db.execute('SELECT execution_id,payload_json FROM audit_execution').fetchone()
        rehearsal.require(json.loads(raw[1])['mensagem'] == 'Synthetic warning')
        db.execute('DELETE FROM audit_execution WHERE execution_id IN (?,?)', ('fifo-one', 'fifo-one'))
        db.execute("DELETE FROM jobs WHERE id IN (?,?) AND state IN ('completed','failed')", ('fifo-one', 'fifo-two'))
    rehearsal.require(store.get('fifo-one') is None)
    rehearsal.require(not (root / 'queue.sqlite3').exists() and not (root / 'executions.sqlite3').exists())
    return {'rollback_de_admissao_conferido': True, 'disputa_entre_conexoes_conferida': True,
            'fifo_empate_created_conferido': True, 'capacidade_e_exclusividade_conferidas': True,
            'prioridade_mensal_conferida': True, 'pad_sem_prova_de_termino_preservado': True,
            'cancelamento_antes_consumo_pad_conferido': True,
            'recuperacao_job_interno_conferida': True, 'eventos_idempotentes_e_sino_conferidos': True,
            'remocao_logica_transacional_conferida': True, 'sqlite_nao_criado': True}


def run(connect, password, progress):
    database = rehearsal.create_database(connect, password, progress)
    progress['stage'] = 'schema_runtime_isolado'
    rehearsal.prepare_schema(connect, database, password)

    def factory(*, read_only=False):
        return rehearsal.connect_admin(connect, database, password, read_only=read_only)

    def validator(cursor):
        rehearsal.identity(cursor, database)
        cursor.execute('SET LOCAL ROLE sentinel_collector')

    empty = {'version': 1, 'jobs': [], 'executions': [], 'last_admission_order': 0}
    repository.AccessReviewHistoryRepository(connection_factory=factory, identity_validator=validator).initialize(
        empty, verify_sources=lambda: True)
    progress['stage'] = 'fluxos_sinteticos_fila_historico'
    with tempfile.TemporaryDirectory(prefix='sentinel-access-review-runtime-') as directory:
        checks = exercise(Path(directory), factory, validator, progress)
    progress['stage'] = 'conferencia_modelo_final'
    snapshot = repository.AccessReviewHistoryRepository(connection_factory=factory, identity_validator=validator).read()
    rehearsal.require(snapshot.payload['last_admission_order'] == 4)
    rehearsal.require(len(snapshot.payload['jobs']) == 2 and not snapshot.payload['executions'])
    return {'modo': 'ensaio_runtime_revisao_acessos_sql_isolado', **checks,
            'contador_e_modelo_final_conferidos': True, 'banco_isolado': database,
            'dados_sinteticos_confirmados_somente_no_isolado': True,
            'permissoes_collector_exercitadas': True,
            'backend_alterado': False, 'jobs_reais_executados': False, 'automate_acionado': False,
            'processos_reais_reconciliados': False, 'documentos_e_manifests_migrados': False,
            'fontes_sqlite_producao_acessadas': False, 'banco_isolado_mantido': True}


def main():
    progress, password = {'stage': 'ambiente'}, None
    try:
        rehearsal.recovery.runtime_guard()
        import psycopg
        progress['stage'] = 'senha_sql_admin'
        password = rehearsal.recovery.admin_password(gui=True)
        print(json.dumps(run(psycopg.connect, password, progress), ensure_ascii=True, indent=2))
        return 0
    except Exception as error:
        sqlstate = getattr(error, 'sqlstate', None)
        report = {'modo': 'ensaio_runtime_revisao_nao_confirmado', 'etapa': progress['stage'],
            'codigo': error.code if isinstance(error, repository.AccessReviewHistoryError) else 'indisponivel',
            'backend_alterado': False, 'jobs_reais_executados': False, 'automate_acionado': False,
            'orientacao': 'Envie este retorno; preserve o banco isolado.'}
        report['sqlstate'] = sqlstate if isinstance(sqlstate, str) and re.fullmatch('[0-9A-Z]{5}', sqlstate) else None
        if 'database' in progress:
            report['banco_isolado'] = progress['database']
        print(json.dumps(report, ensure_ascii=True))
        return 1
    finally:
        password = None


if __name__ == '__main__':
    raise SystemExit(main())
