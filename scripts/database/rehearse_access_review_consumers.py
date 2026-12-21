"""Synthetic production-consumer and retention exercise; no production files/flags."""

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database import rehearse_access_review_history as rehearsal
from services import access_review_history_repository as repository
from services import access_review_history_storage as storage
from services.access_review_history_session import AccessReviewSession


def exercise(root, factory, validator):
    root = Path(root).resolve()
    from services.access_review_v1.persistence import JobStore
    from services.access_review_v1.notifications import store_audit_execution, load_access_review_notifications
    from services.access_review_v1.maintenance import run
    from services.access_review_v1.storage import document_directory

    def connect(path):
        rehearsal.require(Path(path).resolve() == root)
        return AccessReviewSession(connection_factory=factory, identity_validator=validator)

    current = datetime.fromisoformat('2026-12-18T12:00:00+00:00').timestamp()
    identifiers = ['00000000-0000-4000-8000-' + f'{number:012d}' for number in range(1, 5)]
    # Confined substitution: actual consumers route SQL but no selection file is written.
    with patch.object(storage, 'enabled', side_effect=lambda path: Path(path).resolve() == root.resolve()), \
         patch.object(storage, 'connect', side_effect=connect):
        store = JobStore(root)
        values = []
        for identity, age, trigger in zip(identifiers, (50, 1000, 44, 1000), ('manual', 'monthly', 'manual', None)):
            ended = current - age * 86400
            context = {'trigger': trigger, 'requester': None if trigger == 'monthly' else 'synthetic-author'} if trigger else None
            job = {'id': identity, 'kind': 'revisao_acessos', 'status': 'completed',
                   'created_at': ended - 60, 'updated_at': ended, 'meta': {'execution_finished_at': ended}}
            if context:
                job['meta']['attribution'] = context
            store.save(job)
            values.append(job)
            directory = root / 'dados/documentos' / identity
            directory.mkdir(parents=True)
            (directory / 'manifest.json').write_text(json.dumps({'id': identity,
                'created_at': datetime.fromtimestamp(ended - 60, timezone.utc).isoformat(),
                'documents': {}, **({'attribution': context} if context else {})}), encoding='utf-8')
            artifact = root / 'outputs' / identity / 'synthetic.txt'
            artifact.parent.mkdir(parents=True)
            artifact.write_text('synthetic evidence', encoding='utf-8')
            stamp = datetime.fromtimestamp(ended, timezone.utc).isoformat()
            payload = {'execucao_id': identity, 'origem': 'automacao-auditoria', 'status': 'SUCESSO',
                'titulo': 'Synthetic review', 'mensagem': 'Synthetic result', 'severidade': 'informacao', 'data': stamp,
                'resumo': {'executado_em': stamp, 'somente_montagem': False, 'navegador_compartilhado': False,
                    'documentos_validos': True, 'prints_removidos': 0, 'attribution': context,
                    'auditorias': [{'id': 'windows', 'nome': 'Synthetic Windows', 'status': 'OK',
                                   'tentativas': 1, 'inicio': stamp, 'fim': stamp}]}}
            rehearsal.require(store_audit_execution(payload, path=root / 'executions.sqlite3')[1] is True)
        # Payload-only update used by PAD and watchdog must preserve the running state.
        value = dict(values[2], status='running')
        store.save(value)
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            value['meta']['_automate'] = {'state': 'executing'}
            db.execute('UPDATE jobs SET payload=? WHERE id=?', (json.dumps(value), value['id']))
        rehearsal.require(store.get(value['id'])['status'] == 'running')
        value['status'] = 'completed'
        store.save(value)
        rehearsal.require(len(load_access_review_notifications(authorized=True, path=root / 'executions.sqlite3')) == 4)
        result = run(root, now=current, force=True)
        rehearsal.require(result['errors'] == [] and result['removed'] == [identifiers[0]])
        rehearsal.require(store.get(identifiers[0]) is None)
        rehearsal.require(not (root / 'outputs' / identifiers[0]).exists())
        for identity in identifiers[1:]:
            rehearsal.require(store.get(identity) is not None)
            rehearsal.require((root / 'outputs' / identity / 'synthetic.txt').is_file())
            rehearsal.require((document_directory(root, identity) / 'manifest.json').is_file())
        notices = load_access_review_notifications(authorized=True, path=root / 'executions.sqlite3')
        rehearsal.require({notice['id'] for notice in notices} == {'auditoria:' + identity for identity in identifiers[1:]})
        rehearsal.require(not (root / 'queue.sqlite3').exists() and not (root / 'executions.sqlite3').exists())
    return {'consumidores_jobstore_e_sino_conferidos': True, 'atualizacao_payload_pad_conferida': True,
            'retencao_manual_45_dias_conferida': True, 'mensal_antiga_preservada': True,
            'manual_recente_preservada': True, 'origem_desconhecida_preservada': True,
            'manifests_sinteticos_legiveis': True, 'sqlite_nao_criado': True}


def main():
    progress, password = {'stage': 'ambiente'}, None
    try:
        rehearsal.recovery.runtime_guard()
        import psycopg
        password = rehearsal.recovery.admin_password(gui=True)
        database = rehearsal.create_database(psycopg.connect, password, progress)
        progress['stage'] = 'schema_consumidores_isolado'
        rehearsal.prepare_schema(psycopg.connect, database, password)

        def factory(*, read_only=False):
            return rehearsal.connect_admin(psycopg.connect, database, password, read_only=read_only)

        def validator(cursor):
            rehearsal.identity(cursor, database)
            cursor.execute('SET LOCAL ROLE sentinel_collector')

        repo = repository.AccessReviewHistoryRepository(connection_factory=factory, identity_validator=validator)
        repo.initialize({'version': 1, 'jobs': [], 'executions': [], 'last_admission_order': 0}, verify_sources=lambda: True)
        progress['stage'] = 'consumidores_e_retencao_sinteticos'
        with tempfile.TemporaryDirectory(prefix='sentinel-access-review-consumers-') as folder:
            checks = exercise(Path(folder), factory, validator)
        snapshot = repo.read()
        rehearsal.require(len(snapshot.payload['jobs']) == 3 and len(snapshot.payload['executions']) == 3)
        print(json.dumps({'modo': 'ensaio_consumidores_revisao_acessos_sql_isolado', **checks,
            'banco_isolado': database, 'dados_sinteticos_confirmados_somente_no_isolado': True,
            'modelo_final_conferido': True, 'backend_producao_alterado': False,
            'jobs_reais_executados': False, 'automate_acionado': False,
            'fontes_e_documentos_producao_acessados': False, 'banco_isolado_mantido': True}, indent=2))
        return 0
    except Exception as error:
        report = {'modo': 'ensaio_consumidores_revisao_nao_confirmado', 'etapa': progress['stage'],
            'codigo': error.code if isinstance(error, repository.AccessReviewHistoryError) else 'indisponivel',
            'backend_producao_alterado': False, 'jobs_reais_executados': False,
            'orientacao': 'Envie este retorno; preserve o banco isolado.'}
        if 'database' in progress:
            report['banco_isolado'] = progress['database']
        print(json.dumps(report))
        return 1
    finally:
        password = None


if __name__ == '__main__':
    raise SystemExit(main())
