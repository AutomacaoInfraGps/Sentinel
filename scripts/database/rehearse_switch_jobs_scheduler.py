"""Real scheduler business flows with synthetic execution and isolated PostgreSQL only."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database import rehearse_switch_jobs_session as native
from services.switch_update_jobs_session import SwitchJobsSession


def exercise_scheduler(directory, build_scheduler, protector, *, expect_no_sqlite=True, progress=None):
    # These three injected boundaries are the only assessment/auth/execution
    # functions this rehearsal uses. None opens a browser or device connection.
    from services.switch_update_v01.scheduler import SchedulerSettings
    from services.switch_update_v01.main import UpdateAssessment, WebIdentity, UpdateNeedsReview
    directory = Path(directory)
    source = directory / 'InstantOn_1930_3.4.0.6.swi'
    source.write_bytes(b'SYNTHETIC-NOT-A-FIRMWARE-IMAGE')
    clock = [datetime(2026, 9, 18, 12, 0, tzinfo=timezone.utc)]
    calls, recorded = {}, []

    def assessor(url, firmware, **kwargs):
        return UpdateAssessment(url=url, host=urlsplit(url).hostname, firmware=Path(firmware).resolve(),
            expected_model='1930', expected_version='3.4.0.6', current_model='1930',
            current_version='3.3.0.9', decision='update',
            identity=WebIdentity(url=url, title='SYNTHETIC', sys_name='SYNTHETIC',
                                 sys_descr='InstantOn_1930_3.3.0.0 (9)', model='1930'))

    def executor(args, *, switch_password, reporter):
        host = urlsplit(args.url).hostname
        native.require(switch_password == 'synthetic-password')
        calls[host] = calls.get(host, 0) + 1
        if host == '192.0.2.27':
            reporter.emit('waiting_ping', 70, 'synthetic timeout')
            raise UpdateNeedsReview('Synthetic timeout')
        reporter.emit('transfer', 50, 'synthetic transfer')
        if (host == '192.0.2.20' and calls[host] < 3) or host == '192.0.2.26':
            raise RuntimeError('Synthetic transfer failure')
        reporter.emit('complete', 100, 'synthetic complete')

    settings = SchedulerSettings(database_path=directory / 'must-not-exist.sqlite3',
                                 firmware_dir=directory / 'synthetic-artifacts',
                                 log_dir=directory / 'synthetic-logs')
    scheduler = build_scheduler(settings, protector=protector, assessor=assessor,
        credential_validator=lambda *args: None, executor=executor, now=lambda: clock[0])
    # Inventory 050 has already been migrated; do not publish synthetic identity
    # into that production authority while exercising jobs 051.
    scheduler.record_firmware_identity = lambda **values: recorded.append(values)
    owner = 'synthetic-operator'
    def stage(value):
        if progress is not None:
            progress['stage'] = 'scheduler_' + value

    def create(host, *, minutes=1, core=False, region='SQL_FLOW_B', attempts=1):
        return scheduler.create_schedule(owner=owner, scheduled_at=clock[0] + timedelta(minutes=minutes),
            url='https://' + host, username='synthetic-user', password='synthetic-password', firmware=source,
            confirmed_decision='update', max_attempts=attempts, expected_model='1930',
            expected_version='3.4.0.6', switch_name='SYNTHETIC', regional=region, is_core=core)

    stage('core_e_recuperacao')
    core = create('192.0.2.20', minutes=7, core=True, region='SQL_FLOW_A', attempts=3)
    normal = create('192.0.2.21', region='SQL_FLOW_A')
    clock[0] += timedelta(minutes=8)
    claimed = scheduler._claim_next_due()
    native.require(claimed['id'] == normal['id'])
    scheduler._start_attempt(claimed)
    native.require(scheduler.recover_interrupted() == 1)
    native.require(scheduler.get_schedule(normal['id'])['status'] == 'needs_review')
    native.require(scheduler._claim_next_due() is None)
    scheduler.acknowledge_review(normal['id'], owner=owner)
    stage('retry_core')
    for _ in range(3):
        native.require(scheduler.run_due_once() == core['id'])
    detail = scheduler.get_history_detail(core['id'])
    native.require(detail['status'] == 'completed')
    native.require(calls['192.0.2.20'] == 3)
    native.require([r['status'] for r in detail['attempts']] == ['failed', 'failed', 'completed'])

    stage('cancelamento_e_rascunhos')
    cancel = create('192.0.2.22')
    native.require(scheduler.cancel_schedule(cancel['id'], owner=owner)['status'] == 'cancelled')
    draft = scheduler.create_draft(owner=owner, url='https://192.0.2.23', firmware=source)
    scheduled = scheduler.schedule_from_draft(draft_id=draft['draft_token'], owner=owner,
        scheduled_at=clock[0] + timedelta(minutes=1), username='synthetic-user',
        password='synthetic-password', confirmed_decision='update', regional='SQL_FLOW_B')
    scheduler.cancel_schedule(scheduled['id'], owner=owner)
    scheduler.create_draft(owner=owner, url='https://192.0.2.24', firmware=source)
    clock[0] += timedelta(minutes=20)
    native.require(scheduler.cleanup_expired_drafts() == 1)

    stage('sucesso_falha_revisao')
    success, failure, review = (create('192.0.2.' + str(number)) for number in (25, 26, 27))
    clock[0] += timedelta(minutes=2)
    processed = scheduler.run_all_due()
    native.require(set(processed) == {success['id'], failure['id'], review['id']})
    native.require(scheduler.get_schedule(success['id'])['status'] == 'completed')
    native.require(scheduler.get_schedule(failure['id'])['status'] == 'failed')
    native.require(scheduler.get_schedule(review['id'])['status'] == 'needs_review')
    scheduler.acknowledge_review(review['id'], owner=owner)
    stage('historico')
    history = scheduler.list_history(search='SQL_FLOW', limit=100)
    native.require(history['total'] == 7 and len(history['items']) == 7)
    native.require(all('credential_blob' not in row and 'firmware_path' not in row for row in history['items']))
    native.require(calls.get('192.0.2.21', 0) == 0 and calls.get('192.0.2.22', 0) == 0)
    native.require(len(recorded) == 2)
    if expect_no_sqlite:
        native.require(not settings.database_path.exists())
    return {'scheduler_criacao_e_cancelamento': True, 'scheduler_rascunho_e_expiracao': True,
            'scheduler_core_bloqueado_por_revisao': True, 'scheduler_recuperacao_atomica': True,
            'scheduler_retry_core_tres_tentativas': True, 'scheduler_sucesso_falha_e_revisao': True,
            'scheduler_historico_e_filtro': True, 'scheduler_sqlite_nao_criado': not settings.database_path.exists(),
            'execucoes_sinteticas': sum(calls.values()), 'inventario_050_substituido_no_ensaio': True}


def probe(factory, validator, vault, directory, *, progress=None):
    from services.switch_update_v01.scheduler import SwitchUpdateScheduler
    from services.switch_update_jobs_vault import JobsMachineProtector

    class IsolatedScheduler(SwitchUpdateScheduler):
        def _connect(self):
            return SwitchJobsSession(vault, connection_factory=factory, identity_validator=validator)

        def _initialize_database(self):
            with closing(self._connect()) as connection:
                connection.execute('SELECT COUNT(*) FROM scheduled_updates').fetchone()

    runtime = Path(directory).with_name(Path(directory).name + '-scheduler')
    native.private_directory(runtime)
    result = exercise_scheduler(runtime, IsolatedScheduler, JobsMachineProtector(), progress=progress)
    with factory(read_only=True) as connection:
        with connection.cursor() as cursor:
            validator(cursor)
            cursor.execute("SELECT id FROM operacional.switch_update_jobs WHERE owner='synthetic-operator'")
            identities = [row[0] for row in cursor.fetchall()]
    from services.switch_update_jobs_repository import reference
    native.require(all(not vault._store.contains(reference(job, 'password')) for job in identities))
    native.require(all(value == 'synthetic-user' for value in
                       vault.usernames(reference(job, 'username') for job in identities).values()))
    result['senhas_finais_removidas_do_cofre_isolado'] = True
    from services.switch_update_jobs_repository import SwitchUpdateJobsRepository
    snapshot = SwitchUpdateJobsRepository(connection_factory=factory, identity_validator=validator).read()
    native.require(len(snapshot.payload['jobs']) == 9 and len(snapshot.payload['attempts']) == 8)
    result['modelo_normalizado_apos_fluxos_conferido'] = True
    return result


def main():
    progress = {'stage': 'ambiente'}
    password = None
    try:
        native.recovery.runtime_guard()
        native.recovery.assert_backup_directory()
        import psycopg
        progress['stage'] = 'senha_sql_admin'
        password = native.recovery.admin_password(gui=True)
        report = native.run(psycopg.connect, password, progress,
                            extra_probe=lambda *args: probe(*args, progress=progress))
        report.pop('jobs_executados', None)
        report.update(modo='ensaio_scheduler_firmware_sql_isolado', scheduler_importado=True,
                      jobs_reais_executados=False, jobs_sinteticos_executados=True, coletor_executado=False)
        print(json.dumps(report, indent=2, ensure_ascii=True))
        return 0
    except Exception as error:
        from services.switch_update_jobs_repository import SwitchJobsError
        print(json.dumps({'modo': 'ensaio_scheduler_nao_confirmado', 'etapa': progress['stage'],
            'codigo': error.code if isinstance(error, SwitchJobsError) else 'indisponivel',
            'backend_alterado': False, 'jobs_reais_executados': False,
            'orientacao': 'Envie este retorno; preserve o banco isolado.'}))
        return 1
    finally:
        password = None


if __name__ == '__main__':
    raise SystemExit(main())
