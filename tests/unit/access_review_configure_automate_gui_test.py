import io
import sys
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

from services.access_review_v1 import configure_automate as cli


URL = ('https://synthetic.environment.api.powerplatform.com:443/powerautomate/workflows/test'
       '/triggers/manual/paths/invoke?api-version=1&sig=SYNTHETIC_SECRET')


class ConfigureAutomateGuiTest(unittest.TestCase):
    def run_cli(self, secret, store, mode='sas'):
        with patch.object(cli, 'secret_dialog', return_value=secret), \
                patch.object(cli, 'getpass', side_effect=AssertionError('No terminal fallback')), \
                patch.object(cli, 'JsonSecretStore', return_value=store), \
                patch.object(cli, 'probe_signed_endpoint', side_effect=AssertionError('No HTTP')), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            cli.main([mode, '--gui'])
        return output.getvalue()

    def test_gui_saves_exact_url_and_confirms_readback_without_http(self):
        store = Mock()
        values = {cli.SIGNED_URL_REFERENCE: URL}
        store.get_many.return_value = values
        output = self.run_cli(URL, store)
        store.put_many.assert_called_once_with(values)
        store.get_many.assert_called_once_with(values)
        self.assertNotIn('SYNTHETIC_SECRET', output)
        self.assertNotIn('https:', output)

    def test_cancel_never_opens_the_vault(self):
        with patch.object(cli, 'JsonSecretStore') as factory, \
                patch.object(cli, 'secret_dialog', return_value=None), \
                patch('sys.stdout', io.StringIO()):
            cli.main(['sas', '--gui'])
        factory.assert_not_called()

    def test_invalid_input_is_not_silently_cleaned_or_saved(self):
        for value in ('', ' ' + URL, '[' + URL + '](' + URL + ')', URL.replace('https:', 'http:')):
            store = Mock()
            with self.subTest(value='redacted'), patch('sys.stderr', new_callable=io.StringIO) as output, \
                    self.assertRaises(SystemExit):
                self.run_cli(value, store)
            store.put_many.assert_not_called()
            self.assertNotIn('SYNTHETIC_SECRET', output.getvalue())

    def test_gui_unavailable_does_not_fall_back_or_print_exception(self):
        with patch.object(cli, 'secret_dialog', side_effect=RuntimeError(URL)), \
                patch.object(cli, 'getpass') as terminal, \
                patch.object(cli, 'JsonSecretStore') as store, \
                patch('sys.stderr', new_callable=io.StringIO) as output, self.assertRaises(SystemExit):
            cli.main(['sas', '--gui'])
        terminal.assert_not_called()
        store.assert_not_called()
        self.assertNotIn('SYNTHETIC_SECRET', output.getvalue())

    def test_readback_failure_does_not_report_success_or_repeat_write(self):
        for failure in ({}, RuntimeError(URL)):
            store = Mock()
            if isinstance(failure, Exception):
                store.get_many.side_effect = failure
            else:
                store.get_many.return_value = failure
            with patch('sys.stderr', new_callable=io.StringIO) as output, self.assertRaises(SystemExit):
                self.run_cli(URL, store)
            store.put_many.assert_called_once()
            self.assertNotIn('SYNTHETIC_SECRET', output.getvalue())

    def test_gui_cannot_accidentally_run_test_sas(self):
        with patch.object(cli, 'probe_signed_endpoint') as probe, \
                patch.object(cli, 'secret_dialog') as dialog, \
                patch('sys.stderr', io.StringIO()), self.assertRaises(SystemExit):
            cli.main(['test-sas', '--gui'])
        probe.assert_not_called()
        dialog.assert_not_called()

    def test_gui_oauth_uses_existing_client_secret_reference(self):
        store = Mock()
        values = {'access-review/automate/client-secret': 'SYNTHETIC_CLIENT_SECRET'}
        store.get_many.return_value = values
        self.run_cli('SYNTHETIC_CLIENT_SECRET', store, mode='oauth')
        store.put_many.assert_called_once_with(values)

    def test_masked_dialog_reads_clipboard_only_after_paste_action(self):
        tk = ModuleType('tkinter')
        tk.END, tk.TclError = 'end', RuntimeError
        window = Mock()
        window.clipboard_get.return_value = URL
        tk.Tk = Mock(return_value=window)
        tk.ttk = Mock()
        entry = tk.ttk.Entry.return_value
        entry.get.side_effect = ['[' + URL + '](' + URL + ')', URL]
        commands = {}

        def button(*args, **kwargs):
            commands[kwargs['text']] = kwargs['command']
            return Mock()

        tk.ttk.Button.side_effect = button

        def interact():
            window.clipboard_get.assert_not_called()
            commands['Cadastrar / atualizar']()
            window.quit.assert_not_called()
            commands['Colar']()
            commands['Cadastrar / atualizar']()

        window.mainloop.side_effect = interact
        with patch.dict(sys.modules, {'tkinter': tk}):
            self.assertEqual(cli.secret_dialog('sas'), URL)
        self.assertEqual(tk.ttk.Entry.call_args.kwargs['show'], '*')
        entry.insert.assert_called_once_with(0, URL)
        window.quit.assert_called_once_with()
        window.destroy.assert_called_once_with()
        self.assertEqual(entry.delete.call_count, 2)


if __name__ == '__main__':
    unittest.main()
