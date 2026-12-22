"""Opt-in worker tests; no real PostgreSQL, ICMP, credentials or web app imports."""
import ast
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from services import operational_server_connectivity as worker
from scripts.database import sync_server_connectivity as cli
from tests.unit.server_connectivity_import_test import catalog, frozen


class ConnectivityShadowTests(unittest.TestCase):
    def test_disabled_missing_invalid_config_and_wrong_machine_never_connect(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'flag.json'
            for machine, contents in [('RIGEL', None), ('RIGEL', '{}'), ('RIGEL', 'bad'),
                                      ('RIGEL', '{"enabled":"true"}'), ('RIGEL', '{"enabled":false}'),
                                      ('OTHER', '{"enabled":true}')]:
                if contents is not None:
                    path.write_text(contents, encoding='utf-8')
                with patch.dict(os.environ, {'COMPUTERNAME': machine}), patch.object(worker, 'CONFIG_PATH', path), \
                     patch.object(worker, 'read_current_catalog') as read, patch.object(worker, 'connect_collector') as connect:
                    self.assertFalse(worker.poll_server_connectivity(MagicMock()))
                    read.assert_not_called()
                    connect.assert_not_called()
            path.write_text('{"enabled":true}', encoding='utf-8-sig')
            with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL'}), patch.object(worker, 'CONFIG_PATH', path):
                self.assertTrue(worker.automatic_enabled())

    def test_current_reader_uses_capture_validation_without_database(self):
        with patch.object(worker, 'capture_current', return_value=frozen()) as read, \
             patch.object(worker, 'connect_collector') as connect:
            value = worker.read_current_catalog()
            self.assertEqual(value.rows, catalog().rows)
            read.assert_called_once_with(worker.PROJECT_ROOT, now=None)
            connect.assert_not_called()

    def test_success_publication_is_after_commit(self):
        events = []
        value = catalog()
        with patch.object(worker, 'automatic_enabled', return_value=True), patch.object(worker, '_InterprocessFileLock'), \
             patch.object(worker, '_recent_success', return_value=False), patch.object(worker, 'read_current_catalog', return_value=value), \
             patch.object(worker, 'connect_collector') as connect, patch.object(worker, 'write_catalog', return_value='sincronizado') as write, \
             patch.object(worker, 'save_status', side_effect=lambda *_args, **_kwargs: events.append('save')):
            connect.return_value.__exit__.side_effect = lambda *_args: events.append('commit')
            self.assertTrue(worker.poll_server_connectivity(MagicMock()))
            write.assert_called_once_with(connect.return_value.__enter__.return_value, value)
        self.assertEqual(events, ['commit', 'save'])

    def test_failure_does_not_publish_or_leak_details(self):
        for phase in ('lock', 'capture', 'write', 'commit'):
            logger = MagicMock()
            with patch.object(worker, 'automatic_enabled', return_value=True), patch.object(worker, '_InterprocessFileLock') as lock, \
                 patch.object(worker, '_recent_success', return_value=False), patch.object(worker, 'read_current_catalog', return_value=catalog()) as read, \
                 patch.object(worker, 'connect_collector') as connect, patch.object(worker, 'write_catalog') as write, \
                 patch.object(worker, 'save_status') as save:
                if phase == 'lock':
                    lock.side_effect = TimeoutError('PRIVATE-ERROR')
                elif phase == 'capture':
                    read.side_effect = ValueError('PRIVATE-ERROR')
                elif phase == 'write':
                    write.side_effect = ValueError('PRIVATE-ERROR')
                else:
                    connect.return_value.__exit__.side_effect = RuntimeError('PRIVATE-ERROR')
                self.assertFalse(worker.poll_server_connectivity(logger))
                save.assert_not_called()
                if phase in ('lock', 'capture'):
                    connect.assert_not_called()
            self.assertNotIn('PRIVATE-ERROR', str(logger.warning.call_args_list))
            self.assertIn('falha_sincronizacao_conectividade_servidores', str(logger.warning.call_args_list))

    def test_disable_after_lock_capture_or_write_prevents_success(self):
        for flags, connected in [([True, False], False), ([True, True, False], False), ([True, True, True, False], True)]:
            with patch.object(worker, 'automatic_enabled', side_effect=flags), patch.object(worker, '_InterprocessFileLock'), \
                 patch.object(worker, '_recent_success', return_value=False), patch.object(worker, 'read_current_catalog', return_value=catalog()), \
                 patch.object(worker, 'connect_collector') as connect, patch.object(worker, 'write_catalog'), patch.object(worker, 'save_status') as save:
                self.assertFalse(worker.poll_server_connectivity(MagicMock()))
                self.assertEqual(connect.called, connected)
                save.assert_not_called()
                if connected:
                    self.assertIsNotNone(connect.return_value.__exit__.call_args.args[0])

    def test_status_atomic_redacted_and_preserved_if_replace_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'status.json'
            worker.save_status(catalog(), 'sincronizado', path)
            raw = path.read_bytes()
            status = json.loads(raw)
            self.assertTrue(status['sincronizacao_automatica_conectividade'])
            self.assertTrue(status['vinculos_sql_conferidos'])
            self.assertEqual(status['servidores'], 1)
            for private in (b'192.0.2.1', b'REG_TEST', b'id-1', b'password'):
                self.assertNotIn(private, raw)
            with patch.object(worker.os, 'replace', side_effect=OSError('private')), self.assertRaises(OSError):
                worker.save_status(catalog(), 'sincronizado', path)
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(list(path.parent.glob('.server-connectivity-*')), [])

    def test_recent_success_suppresses_duplicate_worker_round(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(worker, 'PUBLICATION_PATH', Path(directory) / 'status.json'), \
             patch.object(worker, 'automatic_enabled', return_value=True), patch.object(worker, '_InterprocessFileLock'), \
             patch.object(worker, 'read_current_catalog', return_value=catalog()) as read, patch.object(worker, 'connect_collector') as connect, \
             patch.object(worker, 'write_catalog', return_value='sincronizado') as write:
            self.assertTrue(worker.poll_server_connectivity(MagicMock()))
            self.assertTrue(worker.poll_server_connectivity(MagicMock()))
            self.assertEqual(read.call_count, 1)
            self.assertEqual(connect.call_count, 1)
            self.assertEqual(write.call_count, 1)

    def test_missing_old_naive_future_or_invalid_status_does_not_suppress_sync(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'status.json'
            with patch.object(worker, 'PUBLICATION_PATH', path):
                self.assertFalse(worker._recent_success())
                now = datetime.now(timezone.utc)
                for stamp in ((now - timedelta(seconds=31)).isoformat(), now.replace(tzinfo=None).isoformat(),
                              (now + timedelta(days=1)).isoformat(), 'bad'):
                    worker.save_status(catalog(), 'sincronizado', path)
                    status = json.loads(path.read_text())
                    status['confirmado_em_utc'] = stamp
                    path.write_text(json.dumps(status))
                    self.assertFalse(worker._recent_success())
                path.write_text('[]')
                self.assertFalse(worker._recent_success())

    def test_current_cli_reports_flag_but_never_starts_worker(self):
        with patch.object(cli, 'capture_current', return_value=frozen()), patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL'}), \
             patch.object(worker, 'automatic_enabled', return_value=True), patch('services.operational_postgres.connect_collector') as connect, \
             patch.object(cli, 'inspect_catalog', return_value={'conteudo_atual_confere': True}), patch.object(cli, 'write_catalog') as write, \
             patch.object(worker, 'start_server_connectivity_sync_worker') as start, redirect_stdout(StringIO()) as output:
            self.assertEqual(cli.main(['--current']), 0)
            connect.assert_called_once_with(read_only=True)
            write.assert_not_called()
            start.assert_not_called()
        self.assertTrue(json.loads(output.getvalue())['sincronizacao_automatica_conectividade'])

    def test_singleton_daemon_worker_retries_after_failure(self):
        existing = MagicMock()
        existing.is_alive.return_value = True
        with patch.object(worker, '_worker', existing):
            self.assertIs(worker.start_server_connectivity_sync_worker(), existing)
        with patch.object(worker, '_worker', None), patch.object(worker.threading, 'Thread') as thread, \
             patch.object(worker, 'poll_server_connectivity', side_effect=[False, StopIteration]) as poll, \
             patch.object(worker, 'monotonic', side_effect=[0, 0, 31]), \
             patch.object(worker, 'WAKE_EVENT') as event:
            worker.start_server_connectivity_sync_worker()
            self.assertTrue(thread.call_args.kwargs['daemon'])
            with self.assertRaises(StopIteration):
                thread.call_args.kwargs['target']()
            self.assertEqual(poll.call_count, 2)
            event.wait.assert_called_once_with(worker.WATCH_SECONDS)

    def test_startup_hook_and_no_equipment_or_live_monitor_imports(self):
        root = Path(__file__).resolve().parents[2]
        startup = (root / 'run_web_service.py').read_text(encoding='utf-8')
        self.assertIn('start_server_connectivity_sync_worker(app.logger)', startup)
        tree = ast.parse((root / 'services/operational_server_connectivity.py').read_text())
        imports = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        self.assertFalse(imports & {'vm_manager', 'services.server_connectivity', 'web_config', 'gerenciador_atualizacoes'})
        self.assertNotIn('subprocess', ast.unparse(tree))


if __name__ == '__main__':
    unittest.main()
