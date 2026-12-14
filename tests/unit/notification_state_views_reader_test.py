"""Actual notification decoration keeps persistent alerts and native writes unchanged."""

import ast
from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from services import notification_state_reader as reader
from services import notification_state_primary as primary
from services import operational_postgres
from tests.unit import notification_state_reader_test as fixtures


class NotificationStateViewsReaderTest(unittest.TestCase):
    setUp = fixtures.NotificationStateReaderTest.setUp
    prepare = fixtures.NotificationStateReaderTest.prepare
    activate = fixtures.NotificationStateReaderTest.activate

    def namespace(self):
        path = reader.CONFIG_PATH.parent / 'native.json'
        path.write_text(json.dumps({'users': self.states}))
        tree = ast.parse((reader.ROOT / 'notification_center.py').read_text(encoding='utf-8'))
        names = {'_load_state', '_write_atomic', 'decorate_with_read_state',
                 'mark_notifications_seen', 'dismiss_notifications'}
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
        ns = {'json': json, 'os': os, 'Path': Path, 'tempfile': tempfile, 'datetime': datetime,
              '_state_lock': reader.threading.Lock(), 'NOTIFICATION_STATE_FILE': path}
        exec(compile(ast.Module(body=functions, type_ignores=[]), 'notification_center.py', 'exec'), ns)
        return ns, path

    def notices(self):
        return [{'id': 'a' * 24, 'persistent': False, 'type': 'event'},
                {'id': 'external:PRIVATE', 'persistent': False, 'type': 'other'},
                {'id': 'a' * 24, 'persistent': True, 'type': 'admin_baseline'}]

    def test_real_reader_matches_existing_decorated_output_for_each_exact_user(self):
        self.activate()
        ns, path = self.namespace()
        before = path.read_bytes()
        for username in ('PRIVATE_USER', 'private_user', 'UNKNOWN_PRIVATE'):
            baseline = ns['decorate_with_read_state'](username, self.notices(), path)
            with patch.object(reader, 'fetch_snapshot') as fetch, \
                    patch.object(reader, 'project_user_state', wraps=reader.project_user_state) as project:
                self.assertEqual(ns['decorate_with_read_state'](username, self.notices()), baseline)
            project.assert_called_once_with(username, self.states.get(username, {}), audit_surface='sino_usuario')
            fetch.assert_not_called()
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(ns['decorate_with_read_state']('PRIVATE_USER', self.notices())[0][-1]['persistent'])
        self.assertFalse(ns['decorate_with_read_state']('PRIVATE_USER', self.notices())[0][-1]['read'])

    def test_explicit_alternative_path_never_uses_sql_state(self):
        self.activate()
        ns, path = self.namespace()
        with patch.object(reader, 'project_user_state') as project:
            ns['decorate_with_read_state']('PRIVATE_USER', self.notices(), path)
        project.assert_not_called()

    def test_optional_error_preserves_native_decorated_contract_and_notification_payload(self):
        ns, path = self.namespace()
        notices = self.notices()
        before = deepcopy(notices)
        expected = ns['decorate_with_read_state']('PRIVATE_USER', notices, path)
        with patch.object(reader, 'project_user_state', side_effect=RuntimeError('PRIVATE')):
            self.assertEqual(ns['decorate_with_read_state']('PRIVATE_USER', notices), expected)
        self.assertEqual(notices, before)

    def test_actual_seen_dismiss_write_only_json_and_reads_immediately_use_updated_local_state(self):
        self.activate()
        ns, path = self.namespace()
        with patch.object(reader, 'project_user_state', wraps=reader.project_user_state) as project, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            ns['mark_notifications_seen']('private_user', ['external:PRIVATE'])
            ns['dismiss_notifications']('private_user', ['external:PRIVATE'])
            project.assert_not_called()
            expected = ns['decorate_with_read_state']('private_user', self.notices(), path)
            self.assertEqual(ns['decorate_with_read_state']('private_user', self.notices()), expected)
            fetch.assert_not_called()
        self.assertEqual(reader._surfaces['sino_usuario']['fallbacks_por_motivo'], {'estado_local_divergente': 1})
        self.assertEqual(json.loads(path.read_text())['users']['PRIVATE_USER'], self.states['PRIVATE_USER'])
        self.assertFalse(expected[0][-1]['read'])

    def test_actual_web_payload_uses_authenticated_user_and_writer_routes_not_reader(self):
        tree = ast.parse((reader.ROOT / 'web_config.py').read_text(encoding='utf-8'))
        payload = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == '_notification_payload')
        calls = [node for node in ast.walk(payload) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == 'decorate_with_read_state']
        self.assertEqual(len(calls), 1)
        self.assertEqual(ast.unparse(calls[0].args[0]), 'current_user.get_id()')
        for name in ('api_notifications_seen', 'api_notifications_clear'):
            function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
            self.assertNotIn('notification_state_reader', ast.unparse(function))
            self.assertNotIn('decorate_with_read_state', ast.unparse(function))

    def test_startup_optional_and_sql_not_inserted_into_native_write_helpers(self):
        tree = ast.parse((reader.ROOT / 'run_web_service.py').read_text(encoding='utf-8'))
        imports = [node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module == 'services.notification_state_reader']
        self.assertEqual(len(imports), 1)
        self.assertTrue(any(isinstance(node, ast.Try) and imports[0] in node.body for node in ast.walk(tree)))
        tree = ast.parse((reader.ROOT / 'notification_center.py').read_text(encoding='utf-8'))
        callers = [node.name for node in tree.body if isinstance(node, ast.FunctionDef) and any(
            isinstance(item, ast.ImportFrom) and item.module == 'services.notification_state_reader' for item in ast.walk(node))]
        self.assertEqual(callers, ['decorate_with_read_state'])


class NotificationReaderFixtureIsolationTest(unittest.TestCase):
    def test_both_legacy_suites_ignore_ambient_sql_only_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / 'production-storage.json'
            guard = Path(folder) / 'production-sql-only.json'
            config.write_text('{"backend":"postgresql"}', encoding='utf-8')
            guard.write_text('{"version":1}', encoding='utf-8')
            original = config.read_bytes(), guard.read_bytes()
            with patch.object(primary, 'CONFIG_PATH', config), \
                    patch.object(primary, 'REQUIRED_PATH', guard), \
                    patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                    patch.object(operational_postgres, 'connect_collector',
                                 side_effect=AssertionError('No production connection')) as connect:
                self.assertTrue(primary.enabled())
                suite = unittest.TestSuite([
                    unittest.defaultTestLoader.loadTestsFromTestCase(fixtures.NotificationStateReaderTest),
                    unittest.defaultTestLoader.loadTestsFromTestCase(NotificationStateViewsReaderTest),
                ])
                result = unittest.TestResult()
                suite.run(result)
                self.assertTrue(result.wasSuccessful(), 'Legacy notification fixture inherited SQL backend')
                self.assertGreater(result.testsRun, 6)
                connect.assert_not_called()
                self.assertTrue(primary.enabled())
            self.assertEqual((config.read_bytes(), guard.read_bytes()), original)
            self.assertEqual(set(Path(folder).iterdir()), {config, guard})


if __name__ == '__main__':
    unittest.main()
