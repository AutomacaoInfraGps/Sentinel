import importlib.util
import io
from pathlib import Path
import unittest
from unittest.mock import Mock, patch


PATH = Path(__file__).resolve().parents[2] / 'scripts/update_appgate_password_from_browser.py'
SPEC = importlib.util.spec_from_file_location('browser_enrollment', PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class BrowserEnrollmentTest(unittest.TestCase):
    def setup_case(self):
        driver, store, user, password = Mock(), Mock(), Mock(), Mock()
        driver.current_url = 'https://firewall.example.test:20443/login'
        driver.execute_script.return_value = True
        store.get.side_effect = ['old-test-secret', 'new-test-secret']
        user.get_property.return_value = 'observador'
        password.get_property.return_value = 'new-test-secret'
        fields = Mock(return_value=(Mock(), user, password))
        return driver, store, user, password, fields

    def run_case(self, driver, store, fields, validate, pause=None):
        MODULE.enroll(driver, store, 'https://firewall.example.test:20443/ng/system/dashboard/1',
                      'observador', fields, validate, pause=pause or Mock())

    def test_browser_candidate_saved_only_after_success_and_never_printed(self):
        driver, store, user, password, fields = self.setup_case()
        def validate(_):
            store.put.assert_not_called()
        with patch('sys.stdout', new_callable=io.StringIO) as output:
            self.run_case(driver, store, fields, validate)
        store.put.assert_called_once_with(MODULE.REFERENCE, 'new-test-secret')
        self.assertNotIn('new-test-secret', output.getvalue())
        self.assertNotIn('old-test-secret', output.getvalue())
        self.assertEqual(driver.execute_script.call_count, 1)

    def test_failed_login_does_not_change_vault(self):
        driver, store, user, password, fields = self.setup_case()
        with patch('sys.stdout', new_callable=io.StringIO), self.assertRaises(TimeoutError):
            self.run_case(driver, store, fields, Mock(side_effect=TimeoutError()))
        store.put.assert_not_called()

    def test_changed_origin_never_reads_browser_secret_or_submits(self):
        driver, store, user, password, fields = self.setup_case()
        driver.current_url = 'https://other.example.test/login'
        with patch('sys.stdout', new_callable=io.StringIO), self.assertRaises(MODULE.EnrollmentError):
            self.run_case(driver, store, fields, Mock())
        password.get_property.assert_not_called()
        store.put.assert_not_called()
        driver.execute_script.assert_not_called()

    def test_manual_navigation_during_pause_does_not_write_or_resubmit(self):
        driver, store, user, password, fields = self.setup_case()
        fields.side_effect = [(Mock(), user, password), False]
        with patch('sys.stdout', new_callable=io.StringIO), self.assertRaises(MODULE.EnrollmentError):
            self.run_case(driver, store, fields, Mock())
        store.put.assert_not_called()
        driver.execute_script.assert_called_once()
        self.assertNotIn('try_login()', driver.execute_script.call_args.args[0])

    def test_diagnostic_describes_field_type_without_values_or_arbitrary_strings(self):
        driver = Mock()
        driver.execute_script.return_value = {
            'username': {'present': True, 'visible': True, 'disabled': False, 'type': 'text'},
            'secretkey': {'present': True, 'visible': True, 'disabled': False,
                          'type': 'text', 'value': 'private-password'},
        }
        result = MODULE.field_diagnostic(driver)
        self.assertIn('secretkey: presente=True', result)
        self.assertIn('tipo=text', result)
        self.assertNotIn('private-password', result)
        self.assertNotIn('.value', driver.execute_script.call_args.args[0])

    def test_visible_revealed_password_is_read_and_validated_without_modification(self):
        driver, store, user, password, fields = self.setup_case()
        with patch('sys.stdout', new_callable=io.StringIO):
            self.run_case(driver, store, fields, Mock())
        password.send_keys.assert_not_called()
        password.clear.assert_not_called()
        store.put.assert_called_once_with(MODULE.REFERENCE, 'new-test-secret')

    def test_username_mismatch_never_submits(self):
        driver, store, user, password, fields = self.setup_case()
        user.get_property.return_value = 'admin'
        with patch('sys.stdout', new_callable=io.StringIO), self.assertRaises(MODULE.EnrollmentError):
            self.run_case(driver, store, fields, Mock())
        store.put.assert_not_called()
        driver.execute_script.assert_not_called()

    def test_unready_handler_does_not_write(self):
        driver, store, user, password, fields = self.setup_case()
        driver.execute_script.return_value = False
        validate = Mock()
        with patch('sys.stdout', new_callable=io.StringIO), self.assertRaises(MODULE.EnrollmentError):
            self.run_case(driver, store, fields, validate)
        store.put.assert_not_called()
        validate.assert_not_called()


if __name__ == '__main__':
    unittest.main()
