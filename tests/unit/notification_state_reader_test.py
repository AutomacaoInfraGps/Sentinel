"""Per-user notification reads never leak another user's marks or override fresh JSON."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from services import notification_state_reader as reader
from services import notification_state_primary as primary
from scripts.database import audit_notification_state_reader as audit
from tests.unit.operational_notification_state_catalog_test import build, payload
from tests.unit.operational_notification_state_shadow_test import Database


class NotificationStateReaderTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.now = datetime.now(timezone.utc)
        self.catalog = build()
        self.states = payload()['users']
        for p in (patch.object(primary, 'CONFIG_PATH', root / 'bell-storage.json'),
                  patch.object(primary, 'REQUIRED_PATH', root / 'bell-sql-only.json'),
                  patch.object(primary, 'check_database', side_effect=AssertionError('No primary SQL checks')),
                  patch.object(primary, 'user_state', side_effect=AssertionError('No primary SQL reads')),
                  patch.object(primary, 'record', side_effect=AssertionError('No primary SQL writes')),
                  patch.object(reader, 'CONFIG_PATH', root / 'read.json'),
                  patch.object(reader, 'STATUS_PATH', root / 'status.json'),
                  patch.object(reader.sync, 'SOURCE_PATH', root / 'state.json'),
                  patch.object(reader.sync, '_settings', return_value={'initial_digest': self.catalog.digest}),
                  patch.object(reader, '_now', return_value=self.now),
                  patch.object(reader.sync, '_now', return_value=self.now + timedelta(seconds=1)),
                  patch.object(reader, '_snapshot', None), patch.object(reader, '_loaded_at', None),
                  patch.object(reader, '_surfaces', {}),
                  patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'})):
            p.start()
            self.addCleanup(p.stop)
        self.database = Database(self.catalog)
        snapshot = reader.sync.prepare_snapshot(self.catalog, reader.sync.SOURCE_PATH, self.catalog.digest, self.now)
        self.marker = self.now, snapshot.digest, snapshot.config_hash
        self.database.marker = self.marker

    def prepare(self, **changes):
        return reader.prepare_snapshot(changes.get('source', self.database.source), changes.get('marker', self.marker),
                                       changes.get('users', self.catalog.users), changes.get('marks', self.catalog.marks),
                                       changes.get('initial_digest', self.catalog.digest), changes.get('now', self.now))

    def activate(self):
        reader.CONFIG_PATH.write_text('{"enabled":true}')
        with patch.object(reader, 'fetch_snapshot', return_value=self.prepare()):
            self.assertTrue(reader.refresh())

    def project(self, username='PRIVATE_USER', local=None):
        return reader.project_user_state(username, deepcopy(self.states.get(username, {}) if local is None else local),
                                         audit_surface='sino_usuario')

    def test_sql_reconstruction_preserves_exact_identity_order_missing_fields_and_naive_text(self):
        self.assertEqual(self.prepare(), self.states)
        self.assertNotEqual(self.prepare()['PRIVATE_USER'], self.prepare()['private_user'])
        self.assertNotIn('cleared_at', self.prepare()['PRIVATE_USER'])
        self.assertIsNone(self.prepare()['private_user']['cleared_at'])

    def test_missing_stale_future_or_naive_marker_blocks_read(self):
        for marker, code in ((None, 'marcador_divergente'),
                             ((self.now - timedelta(seconds=reader.SYNC_TTL_SECONDS + 1), *self.marker[1:]), 'sincronizacao_expirada'),
                             ((self.now + timedelta(seconds=1), *self.marker[1:]), 'marcador_divergente'),
                             ((self.now.replace(tzinfo=None), *self.marker[1:]), 'marcador_divergente')):
            with self.assertRaises(reader.NotificationStateReadError) as exc:
                self.prepare(marker=marker)
            self.assertEqual(exc.exception.code, code)

    def test_sql_tampering_marker_path_and_wrong_initial_load_are_rejected(self):
        changed = list(self.catalog.users)
        changed[0] = (*changed[0][:4], '2026-12-09T00:00:00', *changed[0][5:])
        for changes in ({'users': changed}, {'source': None}, {'initial_digest': '0' * 64},
                        {'marker': (self.now, '0' * 64, self.marker[2])},
                        {'marker': (self.now, self.marker[1], '0' * 64)}):
            with self.assertRaises(reader.NotificationStateReadError):
                self.prepare(**changes)

    def test_invalid_flags_duplicates_gaps_orphans_and_list_absence_not_coerced(self):
        users = list(self.catalog.users)
        invalid = list(users[0])
        invalid[1] = 1
        missing_list = list(users[0])
        missing_list[1] = False
        absent_date = list(users[0])
        absent_date[3] = False
        mark = list(self.catalog.marks[0])
        mark[2] = 2
        orphan = list(self.catalog.marks[0])
        orphan[0] = 'OTHER_PRIVATE'
        for changes in ({'users': [*users, users[0]]}, {'users': [tuple(invalid), *users[1:]]},
                        {'users': [tuple(missing_list), *users[1:]]}, {'users': [tuple(absent_date), *users[1:]]},
                        {'marks': [tuple(mark), *self.catalog.marks[1:]]},
                        {'marks': [tuple(orphan), *self.catalog.marks[1:]]},
                        {'marks': [self.catalog.marks[0], *self.catalog.marks]}, {'users': []}):
            with self.assertRaises(reader.NotificationStateReadError):
                self.prepare(**changes)

    def test_fetch_is_read_only_without_native_json_or_memory_activation(self):
        with patch('services.operational_postgres.connect_collector', return_value=self.database) as connect, \
                patch.object(Path, 'read_bytes', side_effect=AssertionError('No source read')):
            self.assertEqual(reader.fetch_snapshot(), self.states)
        connect.assert_called_once_with(read_only=True)
        self.assertTrue(all(sql.startswith(('SELECT ', 'SET ')) for sql in self.database.queries))
        self.assertIsNone(reader._snapshot)

    def test_retained_sql_rows_are_not_returned(self):
        self.database.users['OLD_PRIVATE'] = (('OLD_PRIVATE', True, False, False, None, False, None), False)
        self.database.marks[('PRIVATE_USER', 'vista', 'OLD_PRIVATE')] = (('PRIVATE_USER', 'vista', 1, 'OLD_PRIVATE'), False)
        with patch('services.operational_postgres.connect_collector', return_value=self.database):
            self.assertEqual(reader.fetch_snapshot(), self.states)

    def test_disabled_default_and_strict_flag_never_query_sql(self):
        with patch.object(reader, 'fetch_snapshot') as fetch:
            for config in (None, '{}', '{"enabled":false}', '{"enabled":"true"}', '[]', 'bad'):
                if config is not None:
                    reader.CONFIG_PATH.write_text(config)
                self.assertFalse(reader.refresh())
            fetch.assert_not_called()

    def test_runtime_guards_before_reading_or_starting(self):
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch('services.operational_postgres.connect_collector') as connect:
                self.assertFalse(reader.enabled())
                self.assertIsNone(reader.start_reader())
                with self.assertRaises(reader.NotificationStateReadError):
                    reader.fetch_snapshot()
                connect.assert_not_called()

    def test_project_returns_only_exact_user_and_independent_copy_no_request_sql(self):
        self.activate()
        with patch.object(reader, 'fetch_snapshot') as fetch:
            for username in self.states:
                self.assertEqual(self.project(username), self.states[username])
            fetch.assert_not_called()
        result = self.project('private_user')
        result['seen_ids'].append('NEW_PRIVATE')
        self.assertNotIn('NEW_PRIVATE', reader._snapshot['private_user']['seen_ids'])
        self.assertNotIn('users', self.project())
        self.assertEqual(reader._surfaces['sino_usuario']['fontes']['postgresql'], 4)

    def test_fresh_json_wins_until_sql_catches_up_without_affecting_other_users(self):
        self.activate()
        for local in (dict(self.states['PRIVATE_USER'], seen_ids=['NEW_PRIVATE']),
                      dict(self.states['PRIVATE_USER'], viewed_at='2026-12-10T19:00:00'),
                      dict(self.states['PRIVATE_USER'], dismissed_ids=[])):
            self.assertEqual(self.project(local=local), local)
        self.assertEqual(self.project('private_user'), self.states['private_user'])
        self.assertEqual(reader._surfaces['sino_usuario']['fontes'], {'postgresql': 1, 'cache_local': 3})

    def test_unknown_user_not_guessed_by_case_whitespace_or_shared_id(self):
        self.activate()
        for username in ('Private_User', ' PRIVATE_USER ', 'UNKNOWN_PRIVATE'):
            local = {'seen_ids': ['a' * 24]}
            self.assertEqual(self.project(username, local), local)
        self.assertEqual(reader._surfaces['sino_usuario']['fallbacks_por_motivo'], {'identidade_nao_confirmada': 3})

    def test_ttl_expiry_future_clock_and_disable_use_local(self):
        self.activate()
        for delta in (11, -1):
            with patch.object(reader, 'monotonic', return_value=reader._loaded_at + delta):
                self.project()
        self.assertEqual(reader._surfaces['sino_usuario']['fallbacks_por_motivo'], {'snapshot_indisponivel': 2})
        reader.CONFIG_PATH.write_text('{"enabled":false}')
        self.project()
        self.assertEqual(reader._surfaces['sino_usuario']['fontes']['cache_local'], 2)

    def test_refresh_failure_clears_memory_and_telemetry_exposes_no_identity(self):
        self.activate()
        self.project()
        self.project('UNKNOWN_PRIVATE')
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('SECRET_PRIVATE')):
            self.assertFalse(reader.refresh())
        self.assertIsNone(reader._snapshot)
        self.assertIsNone(reader._loaded_at)
        status = reader.STATUS_PATH.read_text()
        self.assertNotIn('PRIVATE', status)
        self.assertNotIn('a' * 24, status)
        self.assertEqual(json.loads(status)['diagnostico'], 'falha_na_leitura')

    def test_disable_during_fetch_prevents_activation(self):
        with patch.object(reader, 'enabled', side_effect=[True, False]), \
                patch.object(reader, 'fetch_snapshot', return_value=self.states):
            self.assertFalse(reader.refresh())
        self.assertIsNone(reader._snapshot)

    def test_unknown_surface_and_worker_singleton(self):
        with self.assertRaises(ValueError):
            reader.project_user_state('PRIVATE_USER', {}, audit_surface='clear')
        with patch.object(reader, '_worker', None), patch.object(reader.threading, 'Thread') as thread:
            worker = reader.start_reader()
            self.assertIs(reader.start_reader(), worker)
            thread.assert_called_once()

    def test_default_audit_no_sql_explicit_audit_only_counts_no_memory_activation(self):
        with patch.object(reader, 'fetch_snapshot', return_value=self.states) as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
            fetch.assert_not_called()
            output.seek(0)
            output.truncate(0)
            self.assertEqual(audit.main(['--check-database']), 0)
            result = json.loads(output.getvalue())
            self.assertTrue(result['estado_sql_e_marcador_conferem'])
            self.assertEqual(result['usuarios_confirmados'], 2)
            self.assertEqual(result['marcas_vistas'], 3)
            self.assertEqual(result['marcas_dispensadas'], 1)
            self.assertNotIn('PRIVATE', output.getvalue())
            self.assertIsNone(reader._snapshot)

    def test_explicit_audit_failure_is_sanitized_and_never_activates_snapshot(self):
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('SECRET_PRIVATE')), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main(['--check-database']), 1)
            self.assertFalse(json.loads(output.getvalue())['estado_sql_e_marcador_conferem'])
            self.assertNotIn('PRIVATE', output.getvalue())
            self.assertIsNone(reader._snapshot)

    def test_status_filters_unknown_fields_and_rejects_unsafe_counts_or_reason(self):
        self.activate()
        self.project()
        reader._publish_status('leitura_preparada', None)
        raw = json.loads(reader.STATUS_PATH.read_text())
        raw['SECRET_PRIVATE'] = 'PRIVATE'
        reader.STATUS_PATH.write_text(json.dumps(raw))
        self.assertNotIn('PRIVATE', json.dumps(audit._observed_status()))
        for reason in ('UNKNOWN_PRIVATE', 'estado_local_divergente'):
            value = deepcopy(raw)
            item = value['leituras_observadas']['por_superficie']['sino_usuario']
            item['fallbacks_por_motivo'][reason] = 1
            reader.STATUS_PATH.write_text(json.dumps(value))
            with self.assertRaises(ValueError):
                audit._observed_status()


if __name__ == '__main__':
    unittest.main()
