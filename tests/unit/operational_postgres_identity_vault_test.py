from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from services import operational_postgres_credentials as credentials
from scripts.database import configure_executor_sql as cli


class IdentityVaultTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.scoped = MagicMock(path=self.root/'scoped/secrets.json')
        self.legacy = MagicMock()
        self.scoped.get.return_value = 'SYNTHETIC_SCOPED'
        self.legacy.get.return_value = 'SYNTHETIC_LEGACY'

    def present(self):
        self.scoped.path.parent.mkdir()
        self.scoped.path.write_text('synthetic placeholder')

    def read(self):
        with patch.object(credentials.os, 'name', 'nt'), \
                patch.object(credentials, 'identity_store', return_value=self.scoped), \
                patch.object(credentials, 'JsonSecretStore', return_value=self.legacy):
            return credentials.read_collector_password()

    def test_absent_private_vault_preserves_existing_backend_reader(self):
        self.assertEqual(self.read(), 'SYNTHETIC_LEGACY')
        self.scoped.get.assert_not_called()

    def test_present_private_vault_never_opens_backend_vault(self):
        self.present()
        self.assertEqual(self.read(), 'SYNTHETIC_SCOPED')
        self.legacy.get.assert_not_called()

    def test_private_vault_failure_never_falls_back_to_backend(self):
        self.present()
        for error in (PermissionError('SYNTHETIC'), ValueError('SYNTHETIC')):
            self.scoped.get.side_effect = error
            with self.assertRaises(type(error)):
                self.read()
        self.legacy.get.assert_not_called()

    def test_failure_to_inspect_private_path_does_not_probe_legacy(self):
        with patch.object(Path, 'stat', side_effect=PermissionError('SYNTHETIC')):
            with self.assertRaises(PermissionError):
                self.read()
        self.legacy.get.assert_not_called()

    def test_current_sid_selects_only_its_own_path(self):
        with patch.object(credentials, 'IDENTITY_ROOT', self.root), \
                patch('services.access_review_v1.ad_vault.current_windows_sid') as sid:
            for value in ('S-1-5-21-100', 'S-1-5-21-200'):
                sid.return_value = value
                self.assertEqual(credentials.identity_store().path, self.root/value/'secrets.json')
            sid.return_value = '../../another-account'
            with self.assertRaises(credentials.SecretStoreError):
                credentials.identity_store()

    def test_real_connection_uses_selected_password_and_fixed_sql_role(self):
        from services.operational_postgres import connect_collector
        driver = SimpleNamespace(connect=MagicMock())
        with patch.dict('sys.modules', {'psycopg': driver}), \
                patch.object(credentials, 'read_collector_password', return_value='SYNTHETIC_SCOPED'):
            connect_collector(read_only=True)
        options = driver.connect.call_args.kwargs
        self.assertEqual((options['host'], options['port'], options['dbname'], options['user']),
                         ('127.0.0.1', 5433, 'sentinel', 'sentinel_collector'))
        self.assertEqual(options['password'], 'SYNTHETIC_SCOPED')
        self.assertIn('default_transaction_read_only=on', options['options'])


class ExecutorSqlCliTest(unittest.TestCase):
    def connection(self, identity=('sentinel', 'sentinel_collector', 5433), version=(1,)):
        connect = MagicMock()
        cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [identity, version, None]
        return connect, cursor

    def test_probe_reads_identity_and_history_without_any_mutation(self):
        connect, cursor = self.connection()
        cli.check(connect, lambda: 'SYNTHETIC_PASSWORD', {})
        self.assertIn('default_transaction_read_only=on', connect.call_args.kwargs['options'])
        self.assertTrue(all(call.args[0].startswith(('SET ', 'SELECT ')) for call in cursor.execute.call_args_list))

    def test_vault_error_stops_before_connect(self):
        connect, _ = self.connection()
        progress = {}
        with self.assertRaises(PermissionError):
            cli.check(connect, MagicMock(side_effect=PermissionError('SYNTHETIC')), progress)
        connect.assert_not_called()
        self.assertEqual(progress['stage'], 'credencial_sql_dpapi')

    def test_wrong_destination_or_uninitialized_history_is_refused(self):
        for identity, version in ((('other', 'sentinel_admin', 5432), (1,)),
                                  (('sentinel', 'sentinel_collector', 5433), None)):
            connect, _ = self.connection(identity, version)
            with self.assertRaises(Exception):
                cli.check(connect, lambda: 'SYNTHETIC', {})

    def test_account_mismatch_stops_before_asking_for_password(self):
        output = io.StringIO()
        with patch.object(cli, 'verify_account', side_effect=ValueError('SYNTHETIC_PRIVATE')), \
                patch.object(cli, 'getpass') as ask, redirect_stdout(output):
            self.assertEqual(cli.main(['--register', '--expected-account', 'EXAMPLE\\executor']), 1)
        ask.assert_not_called()
        self.assertNotIn('SYNTHETIC_PRIVATE', output.getvalue())
        self.assertEqual(json.loads(output.getvalue())['etapa'], 'conta_windows')

    def test_account_is_verified_from_process_before_vault_access(self):
        with patch('scripts.database.postgresql_backup.runtime_guard'), \
                patch.object(cli, 'ROOT', Path(r'C:\Automacao')), \
                patch.object(cli.subprocess, 'run', return_value=SimpleNamespace(stdout='EXAMPLE\\executor\n')):
            cli.verify_account('example\\EXECUTOR')
            with self.assertRaises(ValueError):
                cli.verify_account('EXAMPLE\\backend')

    def test_register_writes_only_executor_store_and_confirms_real_reader(self):
        from tests.unit.operational_database_secret_setup_test import FakeStore, FakeConnection
        with TemporaryDirectory() as folder:
            store = FakeStore()
            store.path = Path(folder)/'secrets.json'
            connect, _ = self.connection()
            connect.side_effect = [FakeConnection(), connect.return_value]
            output = io.StringIO()
            with patch.object(cli, 'verify_account'), \
                    patch.object(cli.sys.stdin, 'isatty', return_value=True), \
                    patch.object(cli, 'getpass', return_value='SYNTHETIC_NEW_PASSWORD'), \
                    patch.object(credentials, 'identity_store', return_value=store), \
                    patch.object(credentials, 'read_collector_password', side_effect=lambda: store.get(credentials.REFERENCE)), \
                    patch.dict('sys.modules', {'psycopg': SimpleNamespace(connect=connect)}), redirect_stdout(output):
                self.assertEqual(cli.main(['--register', '--expected-account', 'EXAMPLE\\executor']), 0)
            self.assertEqual(store.writes, [credentials.REFERENCE])
            self.assertEqual(store.get('unrelated/credential'), 'EXISTING_SECRET')
            self.assertNotIn('SYNTHETIC_NEW_PASSWORD', output.getvalue())
            result = json.loads(output.getvalue())
            self.assertTrue(result['operacao_confirmada'])
            self.assertFalse(result['cofre_backend_modificado'])
            self.assertFalse(result['gravacoes_sql_executadas'])

    def test_register_without_console_never_asks_for_visible_password_input(self):
        with TemporaryDirectory() as folder:
            store = SimpleNamespace(path=Path(folder)/'secrets.json')
            with patch.object(cli, 'verify_account'), \
                    patch.object(cli.sys.stdin, 'isatty', return_value=False), \
                    patch.object(cli, 'getpass') as ask, \
                    patch.object(credentials, 'identity_store', return_value=store), \
                    patch.dict('sys.modules', {'psycopg': SimpleNamespace(connect=MagicMock())}), \
                    redirect_stdout(io.StringIO()) as output:
                self.assertEqual(cli.main(['--register', '--expected-account', 'EXAMPLE\\executor']), 1)
            ask.assert_not_called()
            self.assertEqual(json.loads(output.getvalue())['etapa'], 'console_interativo')


if __name__ == '__main__':
    unittest.main()
