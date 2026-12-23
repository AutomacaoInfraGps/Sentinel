"""Synthetic authentication/lockout/expiry/reader scenarios for an isolated SQL copy."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts.database.rehearse_alertad_v1 import require
from services.alertad_v1_sql_core import IsolatedV1Core, CoreError
from services.alertad_v1_sql_reader import IsolatedV1Reader
from services.alertad_v1.src.alertad.contracts import CheckpointAdvance, EventCheckpoint, DirectoryPasswordExpiry
from services.alertad_v1.src.alertad.models import AuthenticationEvent, AccountLockoutEvent
from services.alertad_v1.src.alertad.persistence import CheckpointConflictError
from services.alertad_v1.src.alertad.password_expiry import PasswordExpiryMonitor
from services.alertad_v1.src.alertad import manual_refresh

DATABASE = re.compile(r'sentinel_alertad_v1_accounts_[0-9]{8}_[0-9]{6}_[0-9]{3}')
SIDS = ['S-1-5-21-424242-454545-464646-' + str(1000+i) for i in range(5)]


def scenario(store, peer, reader):
    base = datetime(2026, 12, 23, 15, tzinfo=timezone.utc)
    names = ('Zeta', 'zeta', '\u00c1lvaro', '\u00e1lvaro', 'FoRtInEt')
    accounts = [{'SID': sid, 'SamAccountName': name, 'Enabled': True} for sid, name in zip(SIDS, names)]
    store.sync_monitored_accounts(accounts)
    require([row['account_sid'] for row in reader.list_accounts(now=base)] == [SIDS[i] for i in (4,0,1,2,3)])

    def advance():
        before = store.get_checkpoint('synthetic-auth-sql')
        sequence = before.sequence + 1 if before else 1
        return CheckpointAdvance(before, EventCheckpoint('synthetic-auth-sql',
            'synthetic-position-' + str(sequence), 'synthetic-generation', sequence))

    def auth(record, *, sid=SIDS[0], event_id=4771, at=None, ip='10.0.0.1', outcome='failure'):
        at = at or base - timedelta(minutes=3)
        name = names[SIDS.index(sid)]
        return AuthenticationEvent(event_id, at, record, 'Security', 'synthetic.example.invalid',
            at.isoformat(), sid, name, 'SYNTHETIC', outcome, '0x18' if outcome == 'failure' else '0x0',
            '0x0', ip, 'SYNTHETIC-WS', '3', 'Kerberos')

    def ingest(event):
        return store.add_authentication_event(event, account_sid=event.account_sid,
            account_name=event.account_name, channels=('email',), checkpoint_advance=advance(), now=base)

    for index in range(3):
        require(ingest(auth(index+1, at=base-timedelta(minutes=5-index), ip='10.0.0.'+str(index+1))))
    require(ingest(auth(4, event_id=4625)))
    require(ingest(auth(5, event_id=4776)))
    require(ingest(auth(6, event_id=4624, at=base-timedelta(minutes=2), outcome='success')))
    require(not ingest(auth(1, at=base-timedelta(minutes=5))))
    require(ingest(auth(7, at=base-timedelta(hours=3))))
    account = next(row for row in reader.list_accounts(now=base) if row['account_sid'] == SIDS[0])
    require(account['failures_last_hour'] == 3 and account['events_today'] == 7)
    require('multiplas_origens' in account['signals'])
    require({row.account_alert_kind for row in reader.list_recent() if row.account_sid == SIDS[0]} == {'preventive','critical'})

    for record in range(20,24):
        require(ingest(auth(record, sid=SIDS[4])))
    require(not any(row.account_sid == SIDS[4] for row in reader.list_recent()))

    def lock(record, sid=SIDS[0], event_id=4740, at=None):
        at = at or base - timedelta(minutes=6)
        event = AccountLockoutEvent(event_id, sid, at, record, 'Security',
                                    'synthetic.example.invalid', at.isoformat())
        return store.add_lockout_event(event, checkpoint_advance=advance(), channels=('email',),
                                        account_name=names[SIDS.index(sid)])
    require(lock(50))
    require(lock(51, sid=SIDS[4]))
    require(any(row.account_sid == SIDS[4] and row.account_alert_kind == 'locked' for row in reader.list_recent()))
    histories = reader.list_authentications(account_sid=SIDS[0])
    require(sum(bool(row['after_lockout']) for row in histories) == 5)

    pending = next(row for row in store.due_lockout_checks(base+timedelta(minutes=60)) if row['account_sid'] == SIDS[0])
    require(store.finish_lockout_check(pending, now=base+timedelta(minutes=60), locked_out=None))
    pending = store.get_lockout_state(SIDS[0])
    def finish(index):
        target = store if index == 0 else peer
        return target.finish_lockout_check(pending, now=base+timedelta(minutes=65), locked_out=None)
    with ThreadPoolExecutor(max_workers=2) as pool:
        require(sorted(pool.map(finish, range(2))) == [False, True])
    pending = store.get_lockout_state(SIDS[0])
    require(store.finish_lockout_check(pending, now=base+timedelta(minutes=70), locked_out=None))
    require(store.get_lockout_state(SIDS[0])['locked_out'] == 1)
    require(not any(row['account_sid'] == SIDS[0] for row in store.due_lockout_checks(base+timedelta(hours=2))))
    require(lock(52, at=base+timedelta(minutes=1)))
    pending = store.get_lockout_state(SIDS[0])
    require(store.finish_lockout_check(pending, now=base+timedelta(minutes=71), locked_out=False,
                                      account_name=names[0], channels=('email',)))
    require(not store.finish_lockout_check(pending, now=base+timedelta(minutes=72), locked_out=False))
    require(store.get_lockout_state(SIDS[0])['locked_out'] == 0)
    require(lock(60, sid=SIDS[1], at=base))
    require(lock(61, sid=SIDS[1], event_id=4767, at=base))
    require(lock(62, sid=SIDS[1], at=base-timedelta(minutes=1)))
    require(store.get_lockout_state(SIDS[1])['locked_out'] == 0)

    before = store.status_counts()
    rejected = auth(999, at=base, ip='8.8.8.8')
    try:
        store.add_authentication_event(rejected, account_sid=SIDS[0], account_name=names[0],
            channels=('email',), checkpoint_advance=CheckpointAdvance(None,
                EventCheckpoint('synthetic-auth-sql','invalid-position','synthetic-generation',1)), now=base)
    except CheckpointConflictError:
        pass
    else:
        require(False)
    require(store.status_counts() == before)

    class Directory:
        def __init__(self):
            self.calls = 0
            self.result = DirectoryPasswordExpiry(base+timedelta(days=14),base-timedelta(days=76))
        def read_password_expiry(self, sid):
            require(sid == SIDS[0])
            self.calls += 1
            return self.result
    directory = Directory()
    monitor = PasswordExpiryMonitor(store, directory, deliveries_enabled=True)
    target = {SIDS[0]: accounts[0]}
    require(monitor.run(target,base,('teams:synthetic','email')) == 1)
    require(monitor.run(target,base+timedelta(seconds=1),('teams:synthetic','email')) == 0)
    require(directory.calls == 1 and len(reader.list_password_expiry_notices(now=base)) == 1)
    pending_before = store.status_counts()['pending']
    directory.result = DirectoryPasswordExpiry(base+timedelta(days=90),base)
    with store._connection(immediate=True) as connection:
        manual_refresh.write(connection, manual_refresh.REQUEST_KEY,
            {'id':'synthetic-request','status':'pending','created_at':base.isoformat()})
    require(monitor.run(target,base,('teams:synthetic','email')) == 1)
    with store._connection() as connection:
        request = manual_refresh.read(connection,manual_refresh.REQUEST_KEY)
    require(request['status'] == 'done' and request['checked'] == 1 and request['failed'] == 0)
    require(store.status_counts()['pending'] == pending_before)
    require(not reader.list_password_expiry_notices(now=base))

    first = reader.list_authentications(limit=2)
    second = reader.list_authentications(limit=2,offset=2)
    require(not ({row['event_key'] for row in first} & {row['event_key'] for row in second}))
    require(all('source_order' not in row for row in first))
    require(type(reader.list_accounts(now=base)[0]['after_lockout_events_today']) is int)
    require(len(reader.list_lockout_history()) >= 6)
    require(len(reader.monthly_summary(now=base+timedelta(minutes=75))['months']) == 6)
    require(reader.status().database_mode == 'production' and store.operational_status()['schema_version'] == 7)
    return {'autenticacao_sem_inflar_contagem_por_protocolo':True,
        'replay_e_evento_atrasado_sem_repetir_alerta':True,
        'bloqueio_atrasado_reconcilia_historico':True,
        'excecao_de_acesso_nao_suprime_bloqueio':True,
        'revisao_de_bloqueio_cas_entre_conexoes':True,
        'ad_inconclusivo_nao_desbloqueia_e_limita_tentativas':True,
        'desbloqueio_explicito_e_ordem_temporal_conferidos':True,
        'falha_checkpoint_reverte_autenticacao_alertas_e_fila':True,
        'validade_diaria_e_reset_simulados_sem_envio_extra':True,
        'leitores_paginacao_tipos_e_ordem_ascii_conferidos':True}


def stable_snapshot(peer, reader):
    base = datetime(2026,12,23,15,tzinfo=timezone.utc)
    accounts = [{'SID':sid,'SamAccountName':name,'Enabled':True} for sid,name in
                zip(SIDS,('Zeta','zeta','\u00c1lvaro','\u00e1lvaro','FoRtInEt'))]
    connection = reader._connect()
    try:
        require(connection.execute('SELECT COUNT(*) FROM monitored_accounts WHERE enabled=1').fetchone()[0] == 5)
        peer.sync_monitored_accounts(accounts[:4])
        require(connection.execute('SELECT COUNT(*) FROM monitored_accounts WHERE enabled=1').fetchone()[0] == 5)
    finally:
        connection.close()
    require(len(reader.list_accounts(now=base)) == 4)
    peer.sync_monitored_accounts(accounts)


def snapshot(factory):
    from services.alertad_v1_schema import COLUMNS
    db = factory(read_only=True)
    try:
        with db.cursor() as cursor:
            cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            result = {}
            for table, columns in COLUMNS.items():
                names = 'source_order,'+','.join('"'+column[0]+'"' for column in columns)
                cursor.execute('SELECT '+names+' FROM operacional.alertad_v1_'+table+' ORDER BY source_order LIMIT 10001')
                rows = cursor.fetchall()
                require(len(rows) <= 10000)
                result[table] = rows
            cursor.execute('SELECT source_schema,occurrence_highwater FROM operacional.alertad_v1_state WHERE id=1')
            result['_control'] = cursor.fetchall()
        db.rollback()
        return result
    finally:
        db.close()


def exercise(database, factory):
    require(DATABASE.fullmatch(database) is not None)
    store = IsolatedV1Core(database,connection_factory=factory)
    peer = IsolatedV1Core(database,connection_factory=factory)
    require(store.status_counts()['authentication_events'] == 0 and store.status_counts()['monitored_accounts'] == 0)
    before = snapshot(factory)
    result = scenario(store, peer, IsolatedV1Reader(store))
    stable_snapshot(peer,IsolatedV1Reader(store))
    after = snapshot(factory)
    require(all(all(row in after[table] for row in rows) for table,rows in before.items()))
    return dict(result, dados_anteriores_da_copia_preservados=True,
                snapshot_leitor_estavel_durante_escrita=True)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',required=True)
    args=parser.parse_args(argv)
    try:
        require(DATABASE.fullmatch(args.database) is not None)
        from scripts.database.postgresql_backup import runtime_guard
        from services.operational_postgres_credentials import read_collector_password
        import psycopg
        runtime_guard()
        password=read_collector_password()
        def factory(*,read_only):
            return psycopg.connect(host='127.0.0.1',port=5433,dbname=args.database,
                user='sentinel_collector',password=password,autocommit=False,connect_timeout=5,
                options='-c search_path=pg_catalog -c timezone=UTC')
        report=exercise(args.database,factory)
    except Exception as error:
        print(json.dumps({'modo':'ensaio_contas_alertad_v1_nao_confirmado','etapa':'contas_e_leitores_sql_isolado',
            'codigo':error.code if isinstance(error,CoreError) else 'dados_ou_sql_nao_confirmados',
            'backend_alterado':False,'workers_alterados':False,
            'orientacao':'Preserve os isolados; nao repetir automaticamente.'}))
        return 1
    report.update(modo='ensaio_contas_leitores_alertad_v1_sql_isolado',banco_isolado=args.database,
        dados_sinteticos_confirmados_somente_na_nova_copia=True,backend_alterado=False,
        workers_alterados=False,sqlite_producao_acessado=False,ad_real_consultado=False,
        envios_reais_executados=False,v2_acessado=False,contas_textos_tokens_e_segredos_exportados=False,
        integracao_worker_web_e_ativacao_ainda_pendentes=True)
    print(json.dumps(report,indent=2))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
