import io
import sys
import tempfile
from pathlib import Path
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

from core.secret_store import SecretStoreError
from services.access_review_v1 import ad_vault
from services.access_review_v1 import configure_credentials as cli


class ConfigureCredentialsTest(unittest.TestCase):
    def configure_mock_path(self, store):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        store.path = Path(folder.name) / 'scoped.json'
        legacy = Mock()
        legacy.path = Path(folder.name) / 'absent-legacy.json'
        self.enterContext(patch.object(ad_vault, 'JsonSecretStore', return_value=legacy))

    def run_gui(self, system, credentials, store):
        self.configure_mock_path(store)
        with patch.object(cli, 'credential_dialog', return_value=credentials), \
                patch.object(cli, 'ad_secret_store', return_value=store) as ad, \
                patch.object(cli, 'review_secret_store', return_value=store) as common, \
                patch.object(cli, 'getpass', side_effect=AssertionError('No console prompt')), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            cli.main([system, '--gui'])
        return ad, common, output.getvalue()

    def test_gui_ad_uses_sid_store_and_verifies_roundtrip(self):
        values = {'access-review/ad/username': 'TEST\\synthetic',
                  'access-review/ad/password': ' SYNTHETIC_SECRET '}
        store = Mock()
        store.get_many.return_value = values
        ad, common, output = self.run_gui('ad', ('TEST\\synthetic', ' SYNTHETIC_SECRET '), store)
        ad.assert_called_once_with()
        common.assert_not_called()
        store.put_many.assert_called_once_with(values)
        store.get_many.assert_called_once_with(values)
        self.assertNotIn('SYNTHETIC_SECRET', output)
        self.assertNotIn('TEST\\synthetic', output)

    def test_gui_zabbix_uses_sid_web_store(self):
        store = Mock()
        store.get_many.return_value = {'access-review/zabbix/username': 'synthetic',
                                       'access-review/zabbix/password': 'SYNTHETIC'}
        ad, common, _ = self.run_gui('zabbix', ('synthetic', 'SYNTHETIC'), store)
        common.assert_called_once_with()
        ad.assert_not_called()

    def test_cancel_does_not_open_or_write_any_store(self):
        store = Mock()
        ad, common, _ = self.run_gui('ad', None, store)
        ad.assert_not_called()
        common.assert_not_called()
        store.put_many.assert_not_called()

    def test_invalid_gui_result_never_writes(self):
        for credentials in (('', 'SYNTHETIC'), ('TEST\\synthetic', ''), ('synthetic', 'SYNTHETIC')):
            store = Mock()
            with self.subTest(credentials=credentials), patch('sys.stderr', new_callable=io.StringIO), \
                    self.assertRaises(SystemExit) as error:
                self.run_gui('ad', credentials, store)
            self.assertEqual(error.exception.code, 2)
            store.put_many.assert_not_called()

    def test_unavailable_gui_does_not_fall_back_to_echoing_input(self):
        with patch.object(cli, 'credential_dialog', side_effect=ImportError('PRIVATE')), \
                patch.object(cli, 'getpass') as prompt, patch.object(cli, 'review_secret_store') as store, \
                patch('sys.stderr', new_callable=io.StringIO) as error, self.assertRaises(SystemExit):
            cli.main(['zabbix', '--gui'])
        prompt.assert_not_called()
        store.assert_not_called()
        self.assertNotIn('PRIVATE', error.getvalue())

    def test_vault_error_and_read_mismatch_are_not_success(self):
        for fail_write in (True, False):
            store = Mock()
            store.get_many.return_value = {}
            if fail_write:
                store.put_many.side_effect = SecretStoreError('PRIVATE')
            with self.subTest(fail_write=fail_write), patch('sys.stderr', new_callable=io.StringIO) as error, \
                    self.assertRaises(SystemExit) as exit_code:
                self.run_gui('zabbix', ('synthetic', 'SYNTHETIC'), store)
            self.assertEqual(exit_code.exception.code, 1)
            self.assertNotIn('PRIVATE', error.getvalue())

    def test_terminal_mode_is_preserved_without_loading_gui(self):
        store = Mock()
        self.configure_mock_path(store)
        values = {'access-review/zabbix/username': 'synthetic', 'access-review/zabbix/password': 'SYNTHETIC'}
        store.get_many.return_value = values
        with patch.object(cli, 'getpass', side_effect=['synthetic', 'SYNTHETIC']), \
                patch.object(cli, 'credential_dialog') as dialog, \
                patch.object(cli, 'review_secret_store', return_value=store), patch('sys.stdout', io.StringIO()):
            cli.main(['zabbix'])
        dialog.assert_not_called()
        store.put_many.assert_called_once_with(values)

    def test_dialog_masks_password_and_pastes_only_on_button_action(self):
        tk = ModuleType('tkinter')
        tk.END, tk.TclError = 'end', RuntimeError
        window = Mock()
        window.clipboard_get.return_value = 'SYNTHETIC_CLIPBOARD'
        tk.Tk = Mock(return_value=window)
        tk.ttk = Mock()
        username, password = Mock(), Mock()
        username.get.return_value = 'TEST\\synthetic'
        password.get.return_value = 'SYNTHETIC_CLIPBOARD'
        tk.ttk.Entry.side_effect = [username, password]
        commands = {}

        def button(*args, **kwargs):
            commands[kwargs['text']] = kwargs['command']
            return Mock()

        tk.ttk.Button.side_effect = button
        def interact():
            window.clipboard_get.assert_not_called()
            commands['Colar']()
            commands['Cadastrar / atualizar']()

        window.mainloop.side_effect = interact
        with patch.dict(sys.modules, {'tkinter': tk}):
            result = cli.credential_dialog('ad')
        self.assertEqual(result, ('TEST\\synthetic', 'SYNTHETIC_CLIPBOARD'))
        self.assertEqual(tk.ttk.Entry.call_args_list[1].kwargs['show'], '*')
        password.insert.assert_called_once_with(0, 'SYNTHETIC_CLIPBOARD')
        window.destroy.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
