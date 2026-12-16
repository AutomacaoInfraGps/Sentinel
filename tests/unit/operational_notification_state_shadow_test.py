"""Notification shadow synchronization retains user boundaries and rolls back stale JSON."""

import ast
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from services import operational_notification_state as sync
from scripts.database import sync_notification_state_catalog as cli
from tests.unit.operational_notification_state_catalog_test import build, payload

NOW = datetime(2026, 12, 10, 18, tzinfo=timezone.utc)


class Database:
    """Transactional model of the sync queries, including the active-position index."""

    def __init__(self, catalog):
        self.source = (catalog.source_sha256, catalog.digest) * 2
        self.users = {row[0]: (row, True) for row in catalog.users}
        self.marks = {(row[0], row[1], row[3]): (row, True) for row in catalog.marks}
        self.marker = None
        self.busy = False
        self.queries = []
        self.result = None

    def __enter__(self):
        self.before = deepcopy((self.source, self.users, self.marks, self.marker))
        return self

    def __exit__(self, kind, value, traceback):
        if kind:
            self.source, self.users, self.marks, self.marker = self.before
        return False

    def cursor(self):
        database = self

        class Cursor:
            def __enter__(self):
                return database

            def __exit__(self, *args):
                return False

        return Cursor()

    def execute(self, sql, params=None):
        self.queries.append(sql)
        if sql.startswith(('SET ', 'LOCK ')):
            if sql.startswith('LOCK ') and not sql.endswith(' IN ROW EXCLUSIVE MODE'):
                raise PermissionError('InsufficientPrivilege')
        elif sql.startswith('SELECT current_database()'):
            self.result = ('sentinel', 'sentinel_collector', 5433)
        elif 'pg_try_advisory_xact_lock' in sql:
            self.result = (not self.busy,)
        elif sql.startswith(sync.SOURCE_SQL):
            self.result = self.source
        elif sql.startswith(sync.MARKER_SQL):
            self.result = self.marker
        elif sql.startswith('SELECT ' + sync.USER_COLUMNS):
            self.result = [row for row, active in self.users.values() if active]
        elif sql.startswith('SELECT ' + sync.MARK_COLUMNS):
            self.result = [row for row, active in self.marks.values() if active]
        elif sql.startswith('UPDATE operacional.marcas_estado_notificacoes'):
            self.marks = {key: (row, False) for key, (row, active) in self.marks.items()}
        elif sql.startswith('UPDATE operacional.usuarios_estado_notificacoes'):
            self.users = {key: (row, False) for key, (row, active) in self.users.items()}
        elif sql.startswith('INSERT INTO operacional.usuarios_estado_notificacoes'):
            row = tuple(params[1:])
            self.users[row[0]] = (row, True)
        elif sql.startswith('INSERT INTO operacional.marcas_estado_notificacoes'):
            row = tuple(params[1:])
            key = row[0], row[1], row[3]
            if any(active and existing[:3] == row[:3] and old != key for old, (existing, active) in self.marks.items()):
                raise ValueError('Active position collision')
            self.marks[key] = (row, True)
        elif sql.startswith('UPDATE operacional.fontes_estado_notificacoes'):
            self.source = (*params[:2], *self.source[2:])
        elif sql.startswith('INSERT INTO operacional.sincronizacoes_estado_notificacoes'):
            self.marker = tuple(params[1:])
        else:
            raise AssertionError('Unexpected query')

    def fetchone(self):
        return self.result

    def fetchall(self):
        return self.result


class NotificationStateShadowTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.catalog = build()
        self.database = Database(self.catalog)
        for name, filename in (('SOURCE_PATH', 'source.json'), ('CONFIG_PATH', 'config.json'),
                               ('PUBLICATION_PATH', 'receipt.json'), ('LOCK_PATH', 'shadow.lock')):
            p = patch.object(sync, name, self.root / filename)
            p.start()
            self.addCleanup(p.stop)
        for p in (patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}),
                  patch.object(sync, '_now', return_value=NOW + timedelta(hours=1))):
            p.start()
            self.addCleanup(p.stop)
        sync.SOURCE_PATH.write_text(json.dumps(payload()))
        self.snapshot = sync.prepare_snapshot(self.catalog, sync.SOURCE_PATH, self.catalog.digest, NOW)

    def settings(self, **changes):
        sync.CONFIG_PATH.write_text(json.dumps({'enabled': True, 'initial_digest': self.catalog.digest, **changes}))

    def next_snapshot(self, data, at=None):
        return sync.prepare_snapshot(build(data), sync.SOURCE_PATH, self.catalog.digest, at or NOW + timedelta(minutes=1))

    def write(self, snapshot=None, validate=None):
        with self.database as database:
            return sync.write_snapshot(database, snapshot or self.snapshot,
                                       validate_source=validate or (lambda snapshot: None))

    def test_snapshot_receipt_summary_and_repr_do_not_export_private_state(self):
        text = json.dumps(self.snapshot.receipt()) + json.dumps(self.snapshot.summary()) + repr(self.snapshot)
        self.assertNotIn('PRIVATE', text)
        self.assertNotIn(str(self.root), text)
        self.assertTrue(self.snapshot.summary()['captura_nao_e_horario_das_acoes'])

    def test_digest_pins_path_initial_load_and_content_not_capture_clock(self):
        later = sync.prepare_snapshot(self.catalog, sync.SOURCE_PATH, self.catalog.digest, NOW + timedelta(minutes=1))
        self.assertEqual(later.digest, self.snapshot.digest)
        self.assertNotEqual(sync.prepare_snapshot(self.catalog, self.root / 'other.json', self.catalog.digest, NOW).digest,
                            self.snapshot.digest)
        self.assertNotEqual(sync.prepare_snapshot(self.catalog, sync.SOURCE_PATH, '0' * 64, NOW).digest, self.snapshot.digest)
        for at in (NOW.replace(tzinfo=None), NOW + timedelta(days=1)):
            with self.assertRaises(sync.SnapshotError):
                sync.prepare_snapshot(self.catalog, sync.SOURCE_PATH, self.catalog.digest, at)

    def test_stable_read_and_verification_never_change_source(self):
        before = sync.SOURCE_PATH.read_bytes()
        snapshot = sync.read_current_snapshot(self.catalog.digest, NOW)
        sync.verify_current(snapshot)
        self.assertEqual(sync.SOURCE_PATH.read_bytes(), before)
        sync.SOURCE_PATH.write_text(json.dumps({'users': {'PRIVATE': {}}}))
        with self.assertRaises(sync.SnapshotError):
            sync.verify_current(snapshot)

    def test_changed_during_capture_or_missing_initial_digest_blocks(self):
        with patch.object(Path, 'read_bytes', side_effect=[json.dumps(payload()).encode(), b'changed']):
            with self.assertRaises(sync.SnapshotError):
                sync.read_current_snapshot(self.catalog.digest, NOW)
        with self.assertRaises(sync.SnapshotError):
            sync.read_current_snapshot()

    def test_receipt_round_trip_and_tampering_or_stale_json_rejected(self):
        sync.save_publication(self.snapshot, sync.PUBLICATION_PATH)
        self.assertEqual(sync.load_publication(sync.PUBLICATION_PATH), self.snapshot)
        initial = json.loads(sync.PUBLICATION_PATH.read_text())
        for key, value in (('version', True), ('sha256_arquivo', '0' * 64),
                           ('capturado_em', NOW.replace(tzinfo=None).isoformat()), ('PRIVATE', 'SECRET')):
            invalid = dict(initial, **{key: value})
            sync.PUBLICATION_PATH.write_text(json.dumps(invalid))
            with self.assertRaises((ValueError, sync.SnapshotError)):
                sync.load_publication(sync.PUBLICATION_PATH)

    def test_initial_same_content_creates_marker_without_rewriting_marks(self):
        self.assertEqual(self.write(), 'sem_alteracoes')
        self.assertEqual(self.database.marker, (NOW, self.snapshot.digest, self.snapshot.config_hash))
        self.assertFalse(any(sql.startswith('UPDATE operacional.marcas') for sql in self.database.queries))
        self.assertFalse(any(sql.startswith(('DELETE ', 'GRANT ', 'SET ROLE ')) for sql in self.database.queries))

    def test_changed_lists_reorder_safely_preserve_user_case_types_and_original_times(self):
        self.write()
        data = payload()
        data['users']['PRIVATE_USER']['seen_ids'] = ['external:PRIVATE', 'NEW_PRIVATE', 'a' * 24]
        snapshot = self.next_snapshot(data)
        self.assertEqual(self.write(snapshot), 'sincronizado')
        self.assertEqual(self.database.source[2:], (self.catalog.source_sha256, self.catalog.digest))
        self.assertTrue(self.database.marks[('PRIVATE_USER', 'dispensada', 'a' * 24)][1])
        self.assertTrue(self.database.marks[('private_user', 'vista', 'a' * 24)][1])
        self.assertEqual(self.database.users['PRIVATE_USER'][0][4], '2026-12-10T14:00:00')
        self.assertEqual(self.database.marks[('PRIVATE_USER', 'vista', 'a' * 24)][0][2], 3)

    def test_removed_marks_and_users_retained_but_not_current_or_resurrected(self):
        self.write()
        data = {'users': {'private_user': {'seen_ids': ['NEW_PRIVATE']}}}
        snapshot = self.next_snapshot(data)
        self.write(snapshot)
        self.assertFalse(self.database.users['PRIVATE_USER'][1])
        self.assertFalse(self.database.marks[('private_user', 'vista', 'a' * 24)][1])
        self.assertEqual(sync._read_content(self.database), (snapshot.catalog.users, snapshot.catalog.marks))
        self.assertEqual(self.write(replace(snapshot, captured_at=NOW + timedelta(minutes=2))), 'sem_alteracoes')
        self.assertFalse(self.database.users['PRIVATE_USER'][1])

    def test_shifted_full_list_keeps_retired_mark_and_unique_current_positions(self):
        data = {'users': {'PRIVATE': {'seen_ids': [str(value) for value in range(2000)]}}}
        first = build(data)
        self.database = Database(first)
        snapshot = sync.prepare_snapshot(first, sync.SOURCE_PATH, first.digest, NOW)
        self.write(snapshot)
        data['users']['PRIVATE']['seen_ids'] = [str(value) for value in range(1, 2001)]
        second = sync.prepare_snapshot(build(data), sync.SOURCE_PATH, first.digest, NOW + timedelta(minutes=1))
        self.write(second)
        self.assertEqual(len(self.database.marks), 2001)
        self.assertFalse(self.database.marks[('PRIVATE', 'vista', '0')][1])
        self.assertEqual(sum(active for row, active in self.database.marks.values()), 2000)

    def test_empty_missing_and_null_time_fields_preserve_presence_semantics(self):
        self.write()
        data = {'users': {'PRIVATE_USER': {'seen_ids': [], 'viewed_at': None}, 'private_user': {}}}
        snapshot = self.next_snapshot(data)
        self.write(snapshot)
        self.assertEqual(sync._read_content(self.database), (snapshot.catalog.users, ()))
        self.assertEqual(self.database.users['PRIVATE_USER'][0][1:5], (True, False, True, None))

    def test_busy_lock_wrong_lineage_and_database_tampering_do_not_write(self):
        self.database.busy = True
        with self.assertRaises(sync.SnapshotError):
            self.write()
        self.database.busy = False
        with self.assertRaises(sync.SnapshotError):
            self.write(replace(self.snapshot, initial_digest='0' * 64))
        row = self.database.users['PRIVATE_USER'][0]
        self.database.users['PRIVATE_USER'] = ((*row[:4], 'OTHER_PRIVATE', *row[5:]), True)
        with self.assertRaises(sync.SnapshotError):
            self.write()
        self.assertFalse(any(sql.startswith('INSERT ') for sql in self.database.queries))

    def test_missing_initial_source_or_unmarked_changed_source_blocked(self):
        for source in (None, ('0' * 64, '0' * 64, *self.database.source[2:])):
            self.database.source = source
            with self.assertRaises(sync.SnapshotError):
                self.write()

    def test_old_snapshot_ignored_and_same_capture_conflict_rejected(self):
        self.write()
        self.assertEqual(self.write(replace(self.snapshot, captured_at=NOW - timedelta(seconds=1))), 'captura_mais_antiga_ignorada')
        data = payload()
        data['users']['PRIVATE_USER']['seen_ids'] = ['CHANGED_PRIVATE']
        with self.assertRaises(sync.SnapshotError):
            self.write(self.next_snapshot(data, NOW))

    def test_wrong_marker_path_hash_and_future_clock_blocked(self):
        self.write()
        marker = self.database.marker
        for value in ((marker[0], marker[1], '0' * 64), (marker[0], '0' * 64, marker[2]),
                      (NOW + timedelta(days=1), *marker[1:])):
            self.database.marker = value
            with self.assertRaises(sync.SnapshotError):
                self.write()

    def test_json_change_after_rows_rolls_back_content_source_and_marker(self):
        self.write()
        before = deepcopy((self.database.source, self.database.users, self.database.marks, self.database.marker))
        data = payload()
        data['users']['PRIVATE_USER']['seen_ids'] = ['CHANGED_PRIVATE']
        validate = MagicMock(side_effect=[None, sync.SnapshotError('Fonte mudou.')])
        with self.assertRaises(sync.SnapshotError):
            self.write(self.next_snapshot(data), validate)
        self.assertEqual((self.database.source, self.database.users, self.database.marks, self.database.marker), before)

    def test_wrong_readback_aborts_before_marker_and_source_update(self):
        self.write()
        data = payload()
        data['users']['PRIVATE_USER']['seen_ids'] = ['CHANGED_PRIVATE']
        with patch.object(sync, '_write_rows'):
            with self.assertRaises(sync.SnapshotError):
                self.write(self.next_snapshot(data))
        self.assertEqual(self.database.marker[1], self.snapshot.digest)

    def test_read_only_inspection_full_content_and_marker_no_write(self):
        with patch.object(sync, 'verify_current'):
            report = sync.inspect_snapshot(self.database, self.snapshot)
        self.assertTrue(report['conteudo_atual_confere'])
        self.assertFalse(report['conteudo_ja_sincronizado'])
        self.assertNotIn('PRIVATE', json.dumps(report))
        self.assertTrue(all(sql.startswith(('SELECT ', 'SET ')) for sql in self.database.queries))
        self.write()
        with patch.object(sync, 'verify_current'):
            self.assertTrue(sync.inspect_snapshot(self.database, self.snapshot)['conteudo_ja_sincronizado'])

    def test_disabled_and_hml_worker_do_not_read_source_or_connect(self):
        for host, mode, settings in (('DEV', 'production', True), ('RIGEL', 'hml', True),
                                      ('RIGEL', 'production', False), ('RIGEL', 'production', 'true')):
            self.settings(enabled=settings)
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(sync, 'read_current_snapshot') as read, patch.object(sync, 'connect_collector') as connect:
                self.assertFalse(sync.poll_notification_state(MagicMock()))
                read.assert_not_called()
                connect.assert_not_called()

    def test_enabled_poll_uses_locks_safe_receipt_and_single_transaction(self):
        self.settings()
        with patch.object(sync, 'connect_collector', return_value=self.database) as connect:
            self.assertTrue(sync.poll_notification_state(MagicMock()))
        connect.assert_called_once_with()
        self.assertNotIn('PRIVATE', sync.PUBLICATION_PATH.read_text())
        self.assertIsNotNone(self.database.marker)

    def test_poll_errors_sanitized_and_disable_before_connect_prevents_write(self):
        self.settings()
        logger = MagicMock()
        with patch.object(sync, 'read_current_snapshot', side_effect=RuntimeError('SECRET_PRIVATE')):
            self.assertFalse(sync.poll_notification_state(logger))
        self.assertNotIn('PRIVATE', str(logger.warning.call_args))
        with patch.object(sync, 'enabled', side_effect=[True, False]), patch.object(sync, 'connect_collector') as connect:
            self.assertFalse(sync.poll_notification_state(logger))
            connect.assert_not_called()

    def test_worker_singleton_optional_startup_and_no_notification_center_changes(self):
        with patch.object(sync, '_worker', None), patch.object(sync.threading, 'Thread') as thread:
            worker = sync.start_notification_state_sync_worker()
            self.assertIs(sync.start_notification_state_sync_worker(), worker)
            thread.assert_called_once()
        tree = ast.parse((sync.PROJECT_ROOT / 'run_web_service.py').read_text(encoding='utf-8'))
        imports = [node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module == 'services.operational_notification_state']
        self.assertEqual(len(imports), 1)
        self.assertTrue(any(isinstance(node, ast.Try) and imports[0] in node.body for node in ast.walk(tree)))
        center = (sync.PROJECT_ROOT / 'notification_center.py').read_text(encoding='utf-8')
        self.assertNotIn('operational_notification_state', center)

    def test_actual_seen_dismiss_and_persistent_alert_semantics_unchanged_after_sync(self):
        tree = ast.parse((sync.PROJECT_ROOT / 'notification_center.py').read_text(encoding='utf-8'))
        names = {'_load_state', '_write_atomic', 'decorate_with_read_state',
                 'mark_notifications_seen', 'dismiss_notifications'}
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
        ns = {'json': json, 'os': os, 'Path': Path, 'tempfile': tempfile, 'datetime': datetime,
              '_state_lock': sync.threading.Lock(), 'NOTIFICATION_STATE_FILE': sync.SOURCE_PATH}
        exec(compile(ast.Module(body=functions, type_ignores=[]), 'notification_center.py', 'exec'), ns)
        self.write()
        ns['mark_notifications_seen']('third_PRIVATE', ['a' * 24])
        ns['dismiss_notifications']('private_user', ['a' * 24])
        notices = [{'id': 'a' * 24, 'persistent': False}, {'id': 'a' * 24, 'persistent': True}]
        before = {name: ns['decorate_with_read_state'](name, notices) for name in ('PRIVATE_USER', 'private_user', 'third_PRIVATE')}
        raw = sync.SOURCE_PATH.read_bytes()
        snapshot = sync.read_current_snapshot(self.catalog.digest)
        self.write(snapshot, sync.verify_current)
        self.assertEqual(sync.SOURCE_PATH.read_bytes(), raw)
        self.assertEqual(sync._read_content(self.database), (snapshot.catalog.users, snapshot.catalog.marks))
        self.assertEqual({name: ns['decorate_with_read_state'](name, notices) for name in before}, before)
        self.assertTrue(all(items[-1]['persistent'] and not items[-1]['read'] for items, count in before.values()))

    def test_ddl_preserves_id_unique_and_restricts_grants_and_baseline_updates(self):
        sql = (sync.PROJECT_ROOT / 'scripts/database/sql/034_notification_state_shadow_sync.sql').read_text()
        self.assertIn('DROP CONSTRAINT marcas_estado_notificacoes_pkey', sql)
        self.assertIn('WHERE presente_na_fonte', sql)
        self.assertIn('GRANT UPDATE (arquivo_origem_sha256,digest_carga)', sql)
        self.assertNotIn('GRANT DELETE', sql)
        self.assertNotIn('DROP TABLE', sql)
        self.assertIn('FROM PUBLIC, sentinel_reader, sentinel_api', sql)

    def test_cli_current_is_read_only_no_receipt_or_lock_write(self):
        with patch.object(sync, 'connect_collector', return_value=self.database) as connect, \
                patch.object(sync, '_InterprocessFileLock') as lock, patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(cli.main(['--current', '--initial-digest', self.catalog.digest]), 0)
        connect.assert_called_once_with(read_only=True)
        lock.assert_not_called()
        self.assertFalse(sync.PUBLICATION_PATH.exists())
        self.assertTrue(json.loads(output.getvalue())['conteudo_atual_confere'])

    def test_cli_capture_no_sql_and_apply_requires_digest(self):
        with patch.object(sync, 'connect_collector') as connect, patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(cli.main(['--capture', '--initial-digest', self.catalog.digest,
                                       '--publication', str(sync.PUBLICATION_PATH)]), 0)
            connect.assert_not_called()
        with patch.object(sync, 'connect_collector') as connect, patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(cli.main(['--apply', '--expected-digest', 'wrong', '--publication', str(sync.PUBLICATION_PATH)]), 1)
            connect.assert_not_called()

    def test_cli_apply_failure_rolls_back_and_guard_runs_before_any_read(self):
        sync.save_publication(self.snapshot, sync.PUBLICATION_PATH)
        with patch.object(sync, 'connect_collector', return_value=self.database), \
                patch.object(sync, 'write_snapshot', side_effect=sync.SnapshotError('Fonte mudou.')), \
                patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(cli.main(['--apply', '--expected-digest', self.snapshot.digest,
                                       '--publication', str(sync.PUBLICATION_PATH)]), 1)
        self.assertIsNone(self.database.marker)
        with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'hml'}), \
                patch.object(sync, 'read_current_snapshot') as read, patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(cli.main(['--current']), 1)
            read.assert_not_called()


if __name__ == '__main__':
    unittest.main()
