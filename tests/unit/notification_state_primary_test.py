"""SQL-only behavior without importing web_config or touching a real database."""

import ast
from copy import deepcopy
from datetime import datetime
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from services import notification_state_primary as primary
from services import operational_notification_state as shadow
from scripts.database import migrate_notification_state_primary as cli
from tests.unit import operational_notification_state_shadow_test as fixtures
from tests.unit.operational_notification_state_catalog_test import build, payload


class Database(fixtures.Database):
    def __init__(self, *, active=True):
        super().__init__(build())
        self.states = deepcopy(payload()['users']) if active else {}
        self.activation = (build().digest,) if active else None
        self.commit_failure = False

    def __enter__(self):
        super().__enter__()
        self.primary_before = deepcopy((self.states, self.activation))
        return self

    def __exit__(self, kind, value, traceback):
        if kind or self.commit_failure:
            self.states, self.activation = self.primary_before
        super().__exit__(kind, value, traceback)
        if self.commit_failure:
            raise RuntimeError('PRIVATE commit failure')
        return False

    def execute(self, sql, params=None):
        if 'operacional.estado_sino_' not in sql:
            return super().execute(sql, params)
        self.queries.append(sql)
        if sql.startswith('LOCK '):
            self.assert_lock = sql.endswith(' IN ROW EXCLUSIVE MODE')
        elif sql.startswith('SELECT digest_inicial'):
            self.result = self.activation
        elif sql.startswith('SELECT count(*)'):
            self.result = (len(self.states),) if sql.endswith('estado_sino_usuarios') else (int(self.activation is not None),)
        elif sql.startswith('SELECT usuario,estado'):
            self.result = list(deepcopy(self.states).items())
        elif sql.startswith('SELECT estado'):
            self.result = (deepcopy(self.states[params[0]]),) if params[0] in self.states else None
        elif sql.startswith('INSERT INTO operacional.estado_sino_usuarios'):
            if 'ON CONFLICT' in sql:
                self.states.setdefault(params[0], json.loads(params[1]))
            else:
                if params[0] in self.states:
                    raise ValueError('Duplicate')
                self.states[params[0]] = json.loads(params[1])
        elif sql.startswith('UPDATE operacional.estado_sino_usuarios'):
            self.states[params[1]] = json.loads(params[0])
        elif sql.startswith('INSERT INTO operacional.estado_sino_migracao'):
            if self.activation:
                raise ValueError('Duplicate')
            self.activation = (params[0],)
        else:
            raise AssertionError('Unexpected primary query')


class NotificationStatePrimaryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.database = Database()
        for p in (patch.object(primary, 'CONFIG_PATH', self.root / 'storage.json'),
                  patch.object(primary, 'REQUIRED_PATH', self.root / 'sql-only.json'),
                  patch.object(primary, '_operations', {name: {'confirmadas': 0, 'falhas': 0,
                               'ultima_confirmacao_em_utc': None} for name in ('leitura', 'vista', 'dispensa')}),
                  patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}),
                  patch('services.operational_postgres.connect_collector', return_value=self.database)):
            p.start()
            self.addCleanup(p.stop)

    def activate(self):
        primary.CONFIG_PATH.write_text('{"backend":"postgresql"}')
        primary.REQUIRED_PATH.write_text('{"version":1}')

    def test_default_does_not_select_sql(self):
        self.assertFalse(primary.enabled())
        primary.CONFIG_PATH.write_text('{"backend":"legacy"}')
        self.assertFalse(primary.enabled())

    def test_bad_config_never_silently_selects_json(self):
        for content in ('{', 'true', '{"backend":true}', '{"backend":"postgresql","extra":1}'):
            primary.CONFIG_PATH.write_text(content)
            with self.assertRaises(primary.NotificationStateUnavailable):
                primary.enabled()

    def test_missing_or_downgraded_config_after_cutover_blocks_fallback(self):
        self.activate()
        primary.CONFIG_PATH.unlink()
        with self.assertRaises(primary.NotificationStateUnavailable):
            primary.enabled()
        primary.CONFIG_PATH.write_text('{"backend":"legacy"}')
        with self.assertRaises(primary.NotificationStateUnavailable):
            primary.enabled()

    def test_sql_requires_guard_and_production_context(self):
        self.activate()
        with patch.dict(os.environ, {'SENTINEL_RUNTIME_MODE': 'hml'}):
            with self.assertRaises(primary.NotificationStateUnavailable):
                primary.enabled()
        primary.REQUIRED_PATH.unlink()
        with self.assertRaises(primary.NotificationStateUnavailable):
            primary.enabled()

    def test_read_scopes_exact_username_and_unknown_is_empty(self):
        self.activate()
        self.assertEqual(primary.user_state('PRIVATE_USER'), payload()['users']['PRIVATE_USER'])
        self.assertEqual(primary.user_state('private_user'), payload()['users']['private_user'])
        self.assertEqual(primary.user_state('UNKNOWN'), {})
        self.assertTrue(any('READ ONLY' in query for query in self.database.queries))
        self.assertFalse(any(query.startswith(('INSERT', 'UPDATE')) for query in self.database.queries))

    def test_write_merges_state_and_locks_row_without_touching_shadow(self):
        self.activate()
        other = deepcopy(self.database.states['private_user'])
        result = primary.record('PRIVATE_USER', 'seen', ['new', 'new'])
        self.assertEqual(result['seen_ids'], ['a' * 24, 'external:PRIVATE', 'new'])
        self.assertIsNotNone(datetime.fromisoformat(result['viewed_at']).utcoffset())
        self.assertEqual(self.database.states['private_user'], other)
        self.assertTrue(any(query.endswith(' FOR UPDATE') for query in self.database.queries))
        self.assertFalse(any('marcas_estado_notificacoes' in query for query in self.database.queries))

    def test_new_user_created_in_same_transaction(self):
        self.activate()
        result = primary.record('NewUser', 'dismiss', ['nonhex: ID'])
        self.assertEqual(result['dismissed_ids'], ['nonhex: ID'])
        self.assertNotIn('seen_ids', result)

    def test_commit_failure_returns_no_success_and_restores_transaction(self):
        self.activate()
        before = deepcopy(self.database.states)
        self.database.commit_failure = True
        with self.assertRaises(primary.NotificationStateUnavailable) as caught:
            primary.record('NewUser', 'seen', ['PRIVATE'])
        self.assertEqual(self.database.states, before)
        self.assertNotIn('PRIVATE', str(caught.exception))
        self.assertEqual(primary.read_audit_snapshot()['operacoes_sql']['vista']['confirmadas'], 0)
        self.assertEqual(primary.read_audit_snapshot()['operacoes_sql']['vista']['falhas'], 1)

    def test_audit_counts_backend_operations_only_after_commit_without_private_values(self):
        self.activate()
        primary.user_state('PRIVATE_USER')
        primary.record('PRIVATE_USER', 'seen', ['PRIVATE_EVENT'])
        primary.record('private_user', 'dismiss', ['PRIVATE_EVENT'])
        report = primary.read_audit_snapshot()
        self.assertNotIn('PRIVATE', json.dumps(report))
        for name in ('leitura', 'vista', 'dispensa'):
            self.assertEqual(report['operacoes_sql'][name]['confirmadas'], 1)
        report['operacoes_sql']['vista']['confirmadas'] = 900
        self.assertEqual(primary.read_audit_snapshot()['operacoes_sql']['vista']['confirmadas'], 1)

    def test_health_validation_is_read_only_and_does_not_count_user_operation(self):
        self.activate()
        self.assertEqual(primary.check_database()['usuarios'], 2)
        self.assertTrue(all(entry['confirmadas'] == 0 for entry in primary.read_audit_snapshot()['operacoes_sql'].values()))
        self.assertFalse(any(query.startswith(('INSERT', 'UPDATE')) for query in self.database.queries))

    def test_uninitialized_sql_and_database_outage_do_not_fallback(self):
        self.activate()
        self.database.activation = None
        with self.assertRaises(primary.NotificationStateUnavailable):
            primary.record('PRIVATE_USER', 'seen', ['new'])
        with patch('services.operational_postgres.connect_collector', side_effect=OSError('PRIVATE')):
            for action in (lambda: primary.user_state('PRIVATE_USER'),
                           lambda: primary.record('PRIVATE_USER', 'seen', ['new'])):
                with self.assertRaises(primary.NotificationStateUnavailable):
                    action()

    def test_invalid_payload_rolls_back_new_user(self):
        self.activate()
        for ids in ([None], ['x'] * 501, ['\x00'], [[]]):
            with self.assertRaises(primary.NotificationStateUnavailable):
                primary.record('NewUser', 'seen', ids)
            self.assertNotIn('NewUser', self.database.states)

    def test_invalid_action_does_not_silently_become_read(self):
        self.activate()
        for kind in (None, '', 'other'):
            with self.assertRaises(primary.NotificationStateUnavailable):
                primary.record('PRIVATE_USER', kind, [])
        self.assertEqual(self.database.queries, [])

    def test_corrupt_state_is_not_overwritten(self):
        self.activate()
        self.database.states['PRIVATE_USER'] = {'unexpected': 'PRIVATE'}
        with self.assertRaises(primary.NotificationStateUnavailable):
            primary.record('PRIVATE_USER', 'seen', ['new'])
        self.assertEqual(self.database.states['PRIVATE_USER'], {'unexpected': 'PRIVATE'})

    def test_merge_matches_native_order_limit_and_keeps_other_fields(self):
        state = {'seen_ids': [str(i) for i in range(2000)], 'cleared_at': None}
        result = primary.apply_action(state, 'seen', ['0', 'new', 'new'], '2026-12-10T20:00:00+00:00')
        self.assertEqual(result['seen_ids'], [str(i) for i in range(1, 2000)] + ['new'])
        self.assertIsNone(result['cleared_at'])
        self.assertNotIn('dismissed_ids', result)
        self.assertEqual(len(state['seen_ids']), 2000)

    def native_functions(self):
        tree = ast.parse(
            (Path(__file__).resolve().parents[2] / 'notification_center.py').read_text(encoding='utf-8'))
        names = {'decorate_with_read_state', 'mark_notifications_seen', 'dismiss_notifications'}
        body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
        ns = {'_load_state': MagicMock(side_effect=AssertionError('JSON read forbidden')),
              '_write_atomic': MagicMock(side_effect=AssertionError('JSON write forbidden')),
              'Path': Path, '_state_lock': threading.Lock()}
        exec(compile(ast.Module(body=body, type_ignores=[]), 'notification_center.py', 'exec'), ns)
        return ns

    def test_real_helpers_never_access_files_in_sql_mode_and_preserve_persistent_alerts(self):
        self.activate()
        ns = self.native_functions()
        ns['mark_notifications_seen']('PRIVATE_USER', ['new'])
        ns['dismiss_notifications']('PRIVATE_USER', ['new'])
        decorated, unread = ns['decorate_with_read_state']('PRIVATE_USER', [
            {'id': 'new'}, {'id': 'new', 'persistent': True}, {'id': 'external:PRIVATE'}])
        self.assertEqual(len(decorated), 2)
        self.assertFalse(decorated[0]['read'])
        self.assertTrue(decorated[1]['read'])
        self.assertEqual(unread, 1)
        ns['_load_state'].assert_not_called()
        ns['_write_atomic'].assert_not_called()

    def test_real_helpers_propagate_db_outage_and_reject_alternate_path(self):
        self.activate()
        ns = self.native_functions()
        with patch('services.operational_postgres.connect_collector', side_effect=OSError()):
            for name, args in (('mark_notifications_seen', ['PRIVATE_USER', ['new']]),
                               ('dismiss_notifications', ['PRIVATE_USER', ['new']]),
                               ('decorate_with_read_state', ['PRIVATE_USER', [{'id': 'new'}]])):
                with self.assertRaises(primary.NotificationStateUnavailable):
                    ns[name](*args)
                with self.assertRaises(primary.NotificationStateUnavailable):
                    ns[name](*args, path=self.root / 'no.json')
        ns['_load_state'].assert_not_called()
        ns['_write_atomic'].assert_not_called()

    def test_routes_return_503_not_success_when_database_unavailable(self):
        from flask import Flask, jsonify
        app = Flask(__name__)
        tree = ast.parse((Path(__file__).resolve().parents[2] / 'web_config.py').read_text(encoding='utf-8'))
        for name in ('api_notifications', 'api_notifications_seen', 'api_notifications_clear'):
            function = deepcopy(next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name))
            function.decorator_list = []
            ns = {'jsonify': jsonify, 'current_user': MagicMock(), 'request': MagicMock(),
                  'mark_notifications_seen': MagicMock(side_effect=primary.NotificationStateUnavailable()),
                  'dismiss_notifications': MagicMock(side_effect=primary.NotificationStateUnavailable()),
                  '_notification_payload': MagicMock(side_effect=primary.NotificationStateUnavailable()),
                  'notification_timing': MagicMock()}
            ns['request'].get_json.return_value = {'ids': ['new'], 'username': 'ATTACKER'}
            exec(compile(ast.Module(body=[function], type_ignores=[]), 'web_config.py', 'exec'), ns)
            with app.test_request_context():
                response, status = ns[name]()
                self.assertEqual(status, 503)
                self.assertFalse(response.get_json()['success'])
                self.assertNotIn('ATTACKER', response.get_data(as_text=True))

    def test_shadow_poll_skips_json_and_sql_in_primary_mode(self):
        self.activate()
        with patch.object(shadow, 'enabled', return_value=True), \
                patch.object(shadow, 'read_current_snapshot') as read, \
                patch.object(shadow, 'connect_collector') as connect:
            self.assertFalse(shadow.poll_notification_state(MagicMock()))
            read.assert_not_called()
            connect.assert_not_called()

    def test_migration_copies_exact_reviewed_state_and_rejects_repeated_load(self):
        database = Database(active=False)
        snapshot = shadow.prepare_snapshot(build(), shadow.SOURCE_PATH, build().digest, fixtures.NOW)
        with patch.object(shadow, 'verify_current'), patch.object(shadow, 'SOURCE_PATH', self.root / 'native.json'):
            shadow.SOURCE_PATH.write_text(json.dumps(payload()))
            with database:
                self.assertEqual(cli.initialize(database, snapshot), 2)
            self.assertEqual(database.states, payload()['users'])
            with self.assertRaises(ValueError), database:
                cli.initialize(database, snapshot)

    def test_migration_changed_source_rolls_back_entire_load(self):
        database = Database(active=False)
        snapshot = shadow.prepare_snapshot(build(), shadow.SOURCE_PATH, build().digest, fixtures.NOW)
        with patch.object(shadow, 'verify_current', side_effect=[None, ValueError('changed')]), \
                patch.object(shadow, 'SOURCE_PATH', self.root / 'native.json'):
            shadow.SOURCE_PATH.write_text(json.dumps(payload()))
            with self.assertRaises(ValueError), database:
                cli.initialize(database, snapshot)
        self.assertEqual(database.states, {})
        self.assertIsNone(database.activation)

    def test_sql_inspection_reports_counts_only_without_local_source(self):
        with self.database:
            report = cli.inspect(self.database)
        self.assertEqual(report, {'usuarios': 2, 'marcas_vistas': 3, 'marcas_dispensadas': 1})
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_cli_default_does_not_connect_and_apply_requires_digest_and_stopped_web(self):
        snapshot = shadow.prepare_snapshot(build(), shadow.SOURCE_PATH, build().digest, fixtures.NOW)
        with patch.object(shadow, 'read_current_snapshot', return_value=snapshot), \
                patch('services.operational_postgres.connect_collector') as connect, patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(cli.main([]), 0)
            self.assertEqual(cli.main(['--apply']), 1)
            self.assertEqual(cli.main(['--apply', '--web-stopped', '--expected-digest', 'bad']), 1)
            connect.assert_not_called()

    def test_ddl_no_delete_or_broad_reader_grants(self):
        sql = (Path(__file__).resolve().parents[2] / 'scripts/database/sql/035_notification_state_primary.sql').read_text()
        self.assertIn('COLLATE "C"', sql)
        self.assertIn('GRANT UPDATE (estado,atualizado_em)', sql)
        self.assertNotIn('GRANT DELETE', sql)
        self.assertNotIn('TO sentinel_api', sql)


if __name__ == '__main__':
    unittest.main()
