"""Synthetic SQL scope/health/panel proof; SQLite references exist only in temp."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from services import alertad_v2_capture_sql as core
from services.alertad_v2_publication_sql import PostgresPublication, DATABASE, PREFIX
from services.alertad_v2_effects_sql import PostgresIntegratedEffects
from services.alertad_v2_directory_sql import PostgresDirectoryTasks
from services.alertad_v2.src.alertad_v2.integrated import IntegratedEffects
from services.alertad_v2.src.alertad_v2 import directory_tasks as rules
from services.alertad_v2.src.alertad_v2.runtime import parse_scope, write_health, read_health
from services.alertad_v2.src.alertad_v2.web_projection import build_projection, read_projection, account_details
from services.alertad_v2.src.alertad_v2.contracts import Envelope, PendingEvent, Lane
from services.alertad_v2_bridge import monitor_body, notification_items
from scripts.database.rehearse_alertad_v2_capture_core import require

NOW = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)
SID = 'S-1-5-21-1-2-3-11'
SECOND = 'S-1-5-21-1-2-3-12'
SCOPE = {'assinatura': 'AlertAD-Autenticacoes', 'dominioDns': 'example.test', 'dominioNetbios': 'EXAMPLE',
         'ouSistemas': 'OU=Synthetic,DC=example,DC=test', 'extra_preservado': {'value': None},
         'contas': [{'SID': SID.lower(), 'SamAccountName': 'synthetic-á', 'Enabled': True},
                    {'SID': SECOND, 'SamAccountName': 'synthetic-z', 'Enabled': True},
                    {'SID': 'S-1-5-21-1-2-3-13', 'SamAccountName': 'disabled', 'Enabled': False}]}


def all_business(journal):
    with journal._cursor() as cursor:
        result = {}
        for kind, store in core.STORES.items():
            for name in store['tables']:
                cursor.execute('SELECT * FROM ' + PREFIX + kind + '_' + name + ' ORDER BY source_order LIMIT 5001')
                rows = cursor.fetchall()
                require(len(rows) <= 5000)
                result[kind, name] = rows
        for name in ('source_control', 'table_control'):
            cursor.execute('SELECT * FROM ' + PREFIX + name + ' ORDER BY 1,2')
            result[name] = cursor.fetchall()
        return result


def copy_reference(journal, reference, kind):
    # Only the bounded synthetic clone is read. No actual SQLite source is opened.
    with journal._cursor() as cursor:
        for name, spec in core.STORES[kind]['tables'].items():
            columns = ','.join(column[0] for column in spec['columns'])
            cursor.execute('SELECT ' + columns + ' FROM ' + PREFIX + kind + '_' + name + ' ORDER BY source_order LIMIT 5001')
            rows = cursor.fetchall()
            require(len(rows) <= 5000)
            reference._connection.executemany('INSERT INTO ' + name + '(' + columns + ') VALUES (' +
                                              ','.join('?' for _ in spec['columns']) + ')', rows)
        reference._connection.commit()


def health_payload(component, now=NOW):
    body = {'heartbeat_utc': now.isoformat(), 'status': 'running', 'external_messages': 0}
    if component == 'runtime':
        body.update(coverage={'gaps': 1, 'recovering_ranges': 2}, lane_captured_entries={'recent': 10, 'recovery': 3})
    return body


class Reader:
    def read_password(self, account):
        return rules.PasswordFacts(NOW-timedelta(days=10), NOW-timedelta(days=90))

    def read_lockout(self, account):
        return rules.LockoutFacts(False)


def exercise(database, factory, *, check_contention=True, on_stage=None):
    stage = on_stage or (lambda value: None)
    require(DATABASE.fullmatch(database) is not None)
    store = PostgresPublication(database, factory)
    journal = store.journal
    stage('escopo_sql_com_revisao_e_conteudo_original')
    store.replace_scope(SCOPE, expected_revision=0)
    for component in ('runtime', 'directory', 'publication'):
        store.put_health(component, health_payload(component), expected_revision=0)
    with store.source() as source:
        require(source.scope.accounts == parse_scope(SCOPE).accounts)
        require(source.scope.domains == parse_scope(SCOPE).domains)
        source.cursor.execute('SELECT source_text FROM ' + PREFIX + 'scope_versions WHERE revision=1')
        require(json.loads(source.cursor.fetchone()[0]) == SCOPE)
    with tempfile.TemporaryDirectory(prefix='sentinel-v2-publication-reference-') as temporary:
        root = Path(temporary)
        (root/'published').mkdir()
        with IntegratedEffects(root/'effects.db') as reference, rules.IntegratedDirectoryTasks(root/'directory.db') as ref_directory:
            copy_reference(journal, reference, 'effects')
            copy_reference(journal, ref_directory, 'directory')
            effects, directory = PostgresIntegratedEffects(database, factory), PostgresDirectoryTasks(database, factory)
            scope = parse_scope(SCOPE)
            stage('fixtures_de_painel_sem_ad_ou_envio')
            events = []
            for number in range(9):
                at = NOW+timedelta(seconds=number-100)
                events.append(Envelope('projection-auth-'+str(number), at,
                    json.dumps({'kind': 'authentication', 'account_id': SID, 'account_name': scope.accounts[SID],
                                'event_id': 4771, 'outcome': 'failure', 'ip_address': '192.0.2.1'})))
            for number, code in enumerate((4740, 4767, 4740)):
                events.append(Envelope('projection-lock-'+str(number), NOW+timedelta(seconds=number-20),
                    json.dumps({'kind': 'lockout', 'account_id': SID, 'account_name': scope.accounts[SID], 'event_id': code})))
            rows = tuple(PendingEvent(event, Lane.RECENT, NOW) for event in events)
            for target in (reference, effects):
                target.apply(rows, now=NOW)
                with target._transaction():
                    for number, occurrence in enumerate(('2026-08-01T01:00:00+00:00', '2026-08-01T04:00:00+00:00')):
                        target._connection.execute('INSERT OR IGNORE INTO alerts VALUES(?,?,?,?,?,?,0)',
                            ('projection-month-'+str(number), SECOND, 'critical', occurrence, occurrence, 3))
            for target in (ref_directory, directory):
                target.sync_accounts(tuple(scope.accounts))
                target.plan_day(now=NOW)
                # Tokens never leave the synthetic isolate; use matching deterministic test values.
                with patch.object(rules, 'uuid4', side_effect=[type('Token', (), {'hex': f'{n:032x}'})() for n in range(1, 21)]):
                    target.run_due(Reader(), now=NOW, limit=20)
                target.plan_notices(now=NOW)
                password = target._password(SID)
                with target._transaction():
                    target._notice('projection-direct-expiry', SID, 'password_expired', 'teams',
                        NOW.date().isoformat(), password['cycle'], 10, created_at=NOW)
                    # A duplicate legacy intent must not inflate the monthly summary.
                    target._notice('projection-direct-expiry-duplicate', SID, 'password_expired', 'teams',
                        NOW.date().isoformat(), password['cycle'], 10, created_at=NOW)
                target.record_lockout(SID, 'projection-query-lock', at=NOW-timedelta(minutes=70), locked=True)
                with patch.object(rules, 'uuid4', return_value=type('Token', (), {'hex': 'f'*32})()):
                    target.run_due(Reader(), now=NOW, limit=20)
            before_business = all_business(journal)
            stage('projecao_integral_e_resumos_mensais')
            with store.source() as source:
                reference_health = source.health(now=NOW)
            write_health(root/'health.json', reference_health)
            expected = build_projection(root, scope, now=NOW)
            require(expected['monthly_summary']['months'][0]['access'] == 1)
            require(expected['monthly_summary']['months'][1]['access'] == 1)
            prepared = store.prepare(now=NOW)
            require(prepared['body'] == expected)
            require(store.commit(prepared) == 1)
            # Use the same current per-component health on the file reference after publication.
            with store.source() as source:
                write_health(root/'health.json', source.health(now=NOW))
            write_health(root/'published'/'monitor.json', expected)
            for seconds in (0, 91, -6):
                instant = NOW+timedelta(seconds=seconds)
                # Reference each child independently, as separate health publishers;
                # the SQL reader must not freeze an older embedded child heartbeat.
                with store.source() as source:
                    current_health = source.health(now=instant)
                    write_health(root/'health.json', current_health)
                file_body = read_projection(root, now=instant)
                actual = store.read(now=instant, limit=100)
                require(actual == monitor_body(file_body, limit=100))
                if seconds:
                    require(actual['health']['stale'] and all(not row['access_data_available'] for row in actual['accounts']))
                    require(current_health['directory']['stale'] and current_health['publication']['stale'])
                require(store.read(now=instant, limit=100, notifications=True) == notification_items(file_body, limit=100))
            stage('detalhes_paginados_e_autorizacao_por_escopo')
            for offset in (0, 1, 3, 10, 10000):
                require(store.read(now=NOW, sid=SID, offset=offset, limit=2) == account_details(root, SID, offset=offset, limit=2))
            try:
                store.read(now=NOW, sid='outside-scope')
                raise AssertionError('out-of-scope detail was exposed')
            except LookupError:
                pass
            require(all_business(journal) == before_business)
            stage('cas_publicacao_escopo_health_e_rollback')
            try:
                store.commit(prepared)
                raise AssertionError('stale publisher overwrote current snapshot')
            except core.CaptureSQLError as error:
                require(error.code == 'conflito')
            with store.source() as source:
                _, revisions = store._health(source.cursor, now=NOW)
            pending = store.prepare(now=NOW)
            store.put_health('directory', dict(health_payload('directory'), query_active=True), expected_revision=revisions['directory'])
            store.put_health('runtime', dict(health_payload('runtime'), captured_entries=42), expected_revision=revisions['runtime'])
            require(store.commit(pending) == 2)
            with store.source() as source:
                health, revisions = store._health(source.cursor, now=NOW)
                require(health['directory']['query_active'])
                require(health['captured_entries'] == 42)
            pending = store.prepare(now=NOW)
            store.put_health('publication', dict(health_payload('publication'), status='failed'), expected_revision=revisions['publication'])
            try:
                store.commit(pending)
                raise AssertionError('health update was lost')
            except core.CaptureSQLError as error:
                require(error.code == 'conflito_health')
            require(store.publish(now=NOW) == 3)
            pending = store.prepare(now=NOW)
            with patch.object(store, '_before_commit', side_effect=RuntimeError('synthetic failure')):
                try:
                    store.commit(pending)
                    raise AssertionError('partial publication committed')
                except core.CaptureSQLError:
                    pass
            require(store.prepare(now=NOW)['expected_revision'] == 3)
            @contextmanager
            def uncertain_factory():
                with factory() as connection:
                    yield connection
                raise RuntimeError('synthetic receipt lost')
            try:
                PostgresPublication(database, uncertain_factory).commit(pending)
                raise AssertionError('uncertain commit was not reported')
            except core.CaptureSQLError as error:
                require(error.code == 'commit_incerto')
            require(store.prepare(now=NOW)['expected_revision'] == 4)
            # Re-read before any retry; the stale revision is rejected.
            try:
                store.commit(pending)
                raise AssertionError('uncertain publication blindly repeated')
            except core.CaptureSQLError as error:
                require(error.code == 'conflito')
            pending = store.prepare(now=NOW)
            changed = dict(SCOPE, contas=SCOPE['contas'][:1])
            require(store.replace_scope(changed, expected_revision=1) == 2)
            try:
                store.commit(pending)
                raise AssertionError('old scope was published')
            except core.CaptureSQLError as error:
                require(error.code == 'conflito_escopo')
            try:
                store.read(now=NOW)
                raise AssertionError('old scope projection remained visible')
            except core.CaptureSQLError as error:
                require(error.code == 'projecao_nao_confirmada')
            require(store.replace_scope(SCOPE, expected_revision=2) == 3)
            require(store.publish(now=NOW) == 5)
            stage('falha_sql_sem_fallback_ou_zeros')
            def unavailable_factory():
                raise RuntimeError('synthetic SQL unavailable')
            try:
                PostgresPublication(database, unavailable_factory).read(now=NOW)
                raise AssertionError('SQL outage returned a fabricated projection')
            except core.CaptureSQLError as error:
                require(error.code == 'indisponivel')
            if check_contention:
                stage('disputa_e_snapshot_entre_conexoes')
                with store.source() as source:
                    _, revisions = store._health(source.cursor, now=NOW)
                with journal._cursor(write=True, resource='publication'):
                    try:
                        PostgresPublication(database, factory).put_health('publication', health_payload('publication'), expected_revision=revisions['publication'])
                        raise AssertionError('second publication writer acquired active lock')
                    except core.CaptureSQLBusy:
                        pass
                with store.source() as source:
                    before = source.health(now=NOW)
                    _, current_revisions = store._health(source.cursor, now=NOW)
                    store.put_health('runtime', dict(health_payload('runtime'), captured_entries=999), expected_revision=current_revisions['runtime'])
                    require(source.health(now=NOW) == before)
                with store.source() as source:
                    require(source.health(now=NOW)['captured_entries'] == 999)
                    require(source.health(now=NOW)['directory']['query_active'])
            require(all_business(journal) == before_business)
            effects.close()
            directory.close()
    return dict(escopo_original_e_projecao_normalizada_conferidos=True,
        painel_sino_e_resumos_conferem_com_referencia=True,
        detalhes_paginados_e_escopo_conferidos=True,
        heartbeat_vencido_e_futuro_nao_declaram_saude=True,
        health_por_componente_sem_sobrescrever_outro_processo=True,
        publicacao_e_health_atomicos_com_cas=True,
        escopo_alterado_recusa_projecao_anterior=True,
        rollback_e_commit_incerto_conferidos=True,
        sql_indisponivel_sem_fallback_ou_zeros=True,
        disputa_e_snapshot_postgresql_conferidos=check_contention,
        captura_efeitos_diretorio_mailbox_preservados_apos_fixtures=True,
        worker_web_roles_e_ativacao_ainda_pendentes=True)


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
        result.update(modo='ensaio_leitores_publicacao_alertad_v2_sql_isolado', banco_isolado=args.database,
            dados_sinteticos_somente_na_nova_copia=True, referencia_sqlite_somente_temporaria=True,
            backend_producao_alterado=False, workers_v1_v2_alterados=False, fontes_reais_v2_acessadas=False,
            ad_consultado=False, envios_externos_executados=False,
            contas_payloads_bookmarks_tokens_e_segredos_exportados=False)
        print(json.dumps(result, indent=2))
        return 0
    except Exception as error:
        print(json.dumps(dict(modo='ensaio_publicacao_v2_nao_confirmado', etapa=stage[0],
            codigo=error.code if isinstance(error, core.CaptureSQLError) else 'nao_confirmado',
            sqlstate=error.sqlstate if isinstance(error, core.CaptureSQLError) else None,
            backend_producao_alterado=False, orientacao='Preserve os isolados; envie o retorno sem repetir automaticamente.')))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
