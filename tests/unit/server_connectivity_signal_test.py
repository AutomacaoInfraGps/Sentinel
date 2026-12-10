import ast
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from services import server_connectivity_signal as signal
from services import operational_server_connectivity as worker
from tests.unit.server_connectivity_import_test import catalog


class ConnectivitySignalTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for target, name, value in (
            (signal, 'REQUEST_PATH', self.root / 'request.json'),
            (signal, 'CONFIG_PATH', self.root / 'enabled.json'),
            (worker, 'PUBLICATION_PATH', self.root / 'status.json'),
        ):
            context = patch.object(target, name, value)
            context.start()
            self.addCleanup(context.stop)
        self.flag = signal.CONFIG_PATH
        self.flag.write_text('{"enabled":true}')

    def test_signal_is_durable_unique_and_contains_no_observations(self):
        with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL'}):
            self.assertTrue(signal.request_sync())
            first = signal.read_request_token()
            self.assertTrue(signal.request_sync())
            second = signal.read_request_token()
        self.assertNotEqual(first, second)
        payload = json.loads(signal.REQUEST_PATH.read_text())
        self.assertEqual(set(payload), {'version', 'token', 'requested_at_utc'})
        self.assertEqual(list(self.root.glob('.connectivity-request-*')), [])

    def test_disabled_or_wrong_host_does_not_create_requests(self):
        for machine, contents in [('OTHER', '{"enabled":true}'), ('RIGEL', '{}'),
                                  ('RIGEL', '{"enabled":false}'), ('RIGEL', 'bad')]:
            self.flag.write_text(contents)
            with patch.dict(os.environ, {'COMPUTERNAME': machine}):
                self.assertFalse(signal.request_sync())
            self.assertFalse(signal.REQUEST_PATH.exists())

    def test_notification_write_failure_is_contained_and_previous_request_preserved(self):
        with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL'}):
            signal.request_sync()
            before = signal.REQUEST_PATH.read_bytes()
            with patch.object(signal.os, 'replace', side_effect=OSError('private')):
                self.assertFalse(signal.request_sync())
            self.assertEqual(signal.REQUEST_PATH.read_bytes(), before)
            self.assertEqual(list(self.root.glob('.connectivity-request-*')), [])

    def test_invalid_notification_is_ignored(self):
        for payload in ([], {}, {'version': 1, 'token': 'bad'}, {'version': 2, 'token': 'a' * 32}):
            signal.REQUEST_PATH.write_text(json.dumps(payload))
            self.assertIsNone(signal.read_request_token())

    def test_pending_request_bypasses_recent_success_and_is_acknowledged_after_commit(self):
        token = 'a' * 32
        worker.save_status(catalog(), 'sincronizado', request_token='b' * 32)
        with patch.object(worker, 'automatic_enabled', return_value=True), \
                patch.object(worker, '_InterprocessFileLock'), \
                patch.object(worker, 'read_request_token', return_value=token), \
                patch.object(worker, 'read_current_catalog', return_value=catalog()), \
                patch.object(worker, 'connect_collector') as connect, \
                patch.object(worker, 'write_catalog', return_value='sincronizado') as write:
            self.assertTrue(worker._recent_success())
            def commit(*_):
                self.assertTrue(worker._request_pending(token))
            connect.return_value.__exit__.side_effect = commit
            self.assertTrue(worker.poll_server_connectivity(MagicMock()))
            self.assertFalse(worker._request_pending(token))
            self.assertTrue(worker.poll_server_connectivity(MagicMock()))
            write.assert_called_once()

    def test_new_request_during_commit_remains_pending(self):
        with patch.object(worker, 'automatic_enabled', return_value=True), \
                patch.object(worker, '_InterprocessFileLock'), \
                patch.object(worker, '_recent_success', return_value=False), \
                patch.object(worker, 'read_request_token', return_value='a' * 32), \
                patch.object(worker, 'read_current_catalog', return_value=catalog()), \
                patch.object(worker, 'connect_collector'), \
                patch.object(worker, 'write_catalog', return_value='sincronizado'):
            self.assertTrue(worker.poll_server_connectivity(MagicMock()))
        self.assertFalse(worker._request_pending('a' * 32))
        self.assertTrue(worker._request_pending('b' * 32))

    def test_failed_commit_does_not_acknowledge_pending_request(self):
        worker.save_status(catalog(), 'sincronizado', request_token='b' * 32)
        before = worker.PUBLICATION_PATH.read_bytes()
        with patch.object(worker, 'automatic_enabled', return_value=True), \
                patch.object(worker, '_InterprocessFileLock'), \
                patch.object(worker, 'read_request_token', return_value='a' * 32), \
                patch.object(worker, 'read_current_catalog', return_value=catalog()), \
                patch.object(worker, 'connect_collector') as connect, \
                patch.object(worker, 'write_catalog', return_value='sincronizado'):
            connect.return_value.__exit__.side_effect = OSError('private')
            self.assertFalse(worker.poll_server_connectivity(MagicMock()))
        self.assertEqual(worker.PUBLICATION_PATH.read_bytes(), before)
        self.assertTrue(worker._request_pending('a' * 32))

    def test_failure_backoff_is_not_bypassed_by_frequent_notifications(self):
        with patch.object(worker, '_worker', None), patch.object(worker.threading, 'Thread') as thread, \
                patch.object(worker, 'monotonic', side_effect=[0, 0, 1, 2, 31]), \
                patch.object(worker, 'WAKE_EVENT') as event, \
                patch.object(worker, 'poll_server_connectivity', side_effect=[False, StopIteration]) as poll:
            worker.start_server_connectivity_sync_worker()
            with self.assertRaises(StopIteration):
                thread.call_args.kwargs['target']()
            self.assertEqual(poll.call_count, 2)
            self.assertEqual(event.wait.call_count, 3)

    def test_notifier_has_no_sql_collector_or_equipment_import(self):
        tree = ast.parse(Path(signal.__file__).read_text())
        modules = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        self.assertFalse(modules & {'services.operational_postgres', 'vm_manager',
                                    'scripts.database.sync_server_connectivity', 'core.secret_store'})


if __name__ == '__main__':
    unittest.main()
