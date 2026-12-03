import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
import tempfile
from unittest.mock import Mock, call, patch


ROOT = Path(__file__).resolve().parents[2]


class AppGateLoginTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tree = ast.parse((ROOT / 'gps_print.py').read_text(encoding='utf-8-sig'))
        nodes = [node for node in cls.tree.body if isinstance(node, ast.FunctionDef)
                 and node.name in {'_appgate_post_login_prompt', '_appgate_dashboard_ready',
                                   '_appgate_failure_diagnostic', '_appgate_submit_login',
                                   '_appgate_login_fields', '_appgate_select_status',
                                   '_appgate_status_content_ready'}]
        cls.helpers = {}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), '<appgate>', 'exec'), cls.helpers)

    def driver(self, url='/ng/system/dashboard/1', prompt=None, password=None):
        driver = Mock()
        driver.current_url = 'https://firewall.example.test' + url
        driver.find_element.return_value = SimpleNamespace(text='Dashboard System Information')
        driver.find_elements.side_effect = lambda by, value: (
            ([password] if password else []) if by == 'css selector'
            else ([prompt] if prompt else [])
        )
        return driver

    def button(self, enabled=True, visible=True):
        button = Mock()
        button.is_displayed.return_value = visible
        button.is_enabled.return_value = enabled
        return button

    def login_form(self, mismatch=False):
        driver = Mock()
        driver.execute_script.return_value = 'submitted'
        username, password, submit, hidden = [self.button() for _ in range(4)]
        hidden.is_displayed.return_value = False
        driver.find_elements.return_value = [hidden, password]
        form = Mock()
        password.find_elements.return_value = [form]
        form.find_elements.side_effect = lambda by, selector: (
            [submit] if by == 'xpath' else [username])
        username.get_property.return_value = 'observer-test'
        password.get_property.return_value = 'different' if mismatch else 'synthetic-secret'
        return driver, username, password, submit, form

    def test_login_checks_both_fields_and_calls_real_page_handler_once(self):
        from selenium.webdriver.common.keys import Keys
        driver, username, password, submit, form = self.login_form()
        self.assertTrue(self.helpers['_appgate_submit_login'](driver, 'observer-test', 'synthetic-secret'))
        for field, value in ((username, 'observer-test'), (password, 'synthetic-secret')):
            expected = [
                call(Keys.CONTROL, 'a'), call(Keys.BACKSPACE), call(value), call(Keys.TAB),
            ]
            self.assertEqual(field.send_keys.call_args_list, expected)
            field.clear.assert_not_called()
        submit.click.assert_not_called()
        driver.execute_script.assert_called_once()
        script, user_field, password_field = driver.execute_script.call_args.args
        self.assertIs(user_field, username)
        self.assertIs(password_field, password)
        self.assertIn('try_login();', script)
        self.assertIn('elm_secretkey !== arguments[1]', script)
        driver.execute_cdp_cmd.assert_not_called()

    def test_mismatched_browser_value_prevents_submission_without_secret_in_error(self):
        driver, username, password, submit, form = self.login_form(mismatch=True)
        with self.assertRaises(RuntimeError) as error:
            self.helpers['_appgate_submit_login'](driver, 'observer-test', 'synthetic-secret')
        self.assertNotIn('synthetic-secret', str(error.exception))
        self.assertIn('usuario_confere=True; senha_confere=False', str(error.exception))
        submit.click.assert_not_called()

    def test_exact_fortigate_ids_exclude_token_password_field(self):
        driver, username, password, submit, form = self.login_form()
        self.helpers['_appgate_login_fields'](driver)
        self.assertEqual(driver.find_elements.call_args.args, (
            'css selector', 'input#secretkey'))
        self.assertEqual(form.find_elements.call_args.args, (
            'css selector', "input#username[name='username']"))

    def test_busy_or_uninitialized_page_never_retries_submission(self):
        for state in ('request_in_progress', 'form_not_ready'):
            with self.subTest(state=state):
                driver, username, password, submit, form = self.login_form()
                driver.execute_script.return_value = state
                with self.assertRaisesRegex(RuntimeError, 'login nao reenviado'):
                    self.helpers['_appgate_submit_login'](driver, 'observer-test', 'synthetic-secret')
                driver.execute_script.assert_called_once()

    def test_handler_failure_is_redacted_and_not_retried(self):
        driver, username, password, submit, form = self.login_form()
        driver.execute_script.side_effect = RuntimeError('synthetic-secret')
        with self.assertRaises(RuntimeError) as error:
            self.helpers['_appgate_submit_login'](driver, 'observer-test', 'synthetic-secret')
        self.assertNotIn('synthetic-secret', str(error.exception))
        driver.execute_script.assert_called_once()

    def test_username_mismatch_is_distinguished_without_exporting_values(self):
        driver, username, password, submit, form = self.login_form()
        username.get_property.return_value = 'wrong-user'
        with self.assertRaises(RuntimeError) as error:
            self.helpers['_appgate_submit_login'](driver, 'observer-test', 'synthetic-secret')
        self.assertIn('usuario_confere=False; senha_confere=True', str(error.exception))
        for private_value in ('wrong-user', 'observer-test', 'synthetic-secret'):
            self.assertNotIn(private_value, str(error.exception))
        submit.click.assert_not_called()
        driver.execute_script.assert_not_called()

    def test_password_keyboard_mismatch_uses_edge_input_then_rechecks(self):
        from selenium.webdriver.common.keys import Keys
        driver, username, password, submit, form = self.login_form()
        password.get_property.side_effect = ['keyboard-transformed', 'synthetic-secret']
        self.assertTrue(self.helpers['_appgate_submit_login'](driver, 'observer-test', 'synthetic-secret'))
        driver.execute_cdp_cmd.assert_called_once_with('Input.insertText', {'text': 'synthetic-secret'})
        driver.execute_script.assert_called_once()
        self.assertEqual(password.get_property.call_count, 2)
        self.assertNotIn(call(Keys.ENTER), password.send_keys.call_args_list)
        submit.click.assert_not_called()

    def test_failed_edge_input_does_not_submit(self):
        from selenium.webdriver.common.keys import Keys
        driver, username, password, submit, form = self.login_form(mismatch=True)
        with self.assertRaises(RuntimeError) as error:
            self.helpers['_appgate_submit_login'](driver, 'observer-test', 'synthetic-secret')
        self.assertIn('senha_confere=False', str(error.exception))
        self.assertNotIn('synthetic-secret', str(error.exception))
        submit.click.assert_not_called()
        self.assertNotIn(call(Keys.ENTER), password.send_keys.call_args_list)

    def test_edge_input_error_does_not_export_password_or_submit(self):
        from selenium.webdriver.common.keys import Keys
        driver, username, password, submit, form = self.login_form(mismatch=True)
        driver.execute_cdp_cmd.side_effect = RuntimeError('synthetic-secret')
        with self.assertRaises(RuntimeError) as error:
            self.helpers['_appgate_submit_login'](driver, 'observer-test', 'synthetic-secret')
        self.assertNotIn('synthetic-secret', str(error.exception))
        self.assertNotIn(call(Keys.ENTER), password.send_keys.call_args_list)

    def test_interactive_hook_pauses_before_submission_and_rechecks_manual_edit(self):
        driver, username, password, submit, form = self.login_form()
        def pause(user_matches, password_matches):
            self.assertTrue(user_matches)
            self.assertTrue(password_matches)
            submit.click.assert_not_called()
            password.get_property.return_value = 'manual-value-does-not-match'
        with self.assertRaises(RuntimeError):
            self.helpers['_appgate_submit_login'](
                driver, 'observer-test', 'synthetic-secret', before_submit=pause)
        submit.click.assert_not_called()

    def test_interactive_hook_accepts_corrected_value_without_another_autofill(self):
        driver, username, password, submit, form = self.login_form(mismatch=True)
        def pause(user_matches, password_matches):
            self.assertTrue(user_matches)
            self.assertFalse(password_matches)
            submit.click.assert_not_called()
            password.get_property.return_value = 'synthetic-secret'
        self.assertTrue(self.helpers['_appgate_submit_login'](
            driver, 'observer-test', 'synthetic-secret', before_submit=pause))
        from selenium.webdriver.common.keys import Keys
        driver.execute_script.assert_called_once()
        self.assertNotIn(call(Keys.ENTER), password.send_keys.call_args_list)
        submit.click.assert_not_called()

    def test_interactive_mode_requires_terminal_before_any_collection(self):
        function = next(node for node in self.tree.body if isinstance(node, ast.FunctionDef)
                        and node.name == 'gerar_print_appgate')
        namespace = {'Path': Path}
        exec(compile(ast.Module(body=[function], type_ignores=[]), '<collector>', 'exec'), namespace)
        stream = Mock()
        stream.isatty.return_value = False
        with patch('sys.stdin', stream), self.assertRaisesRegex(RuntimeError, 'terminal interativo'):
            namespace['gerar_print_appgate'](diagnostico_interativo=True)

    def test_interactive_pause_relocates_replaced_form_without_refilling(self):
        from selenium.common.exceptions import StaleElementReferenceException
        driver, username, password, submit, form = self.login_form()
        new_driver, new_user, new_password, new_submit, new_form = self.login_form()
        def pause(*_):
            username.get_property.side_effect = StaleElementReferenceException()
            password.get_property.side_effect = StaleElementReferenceException()
            driver.find_elements.side_effect = new_driver.find_elements
        self.assertTrue(self.helpers['_appgate_submit_login'](
            driver, 'observer-test', 'synthetic-secret', before_submit=pause))
        from selenium.webdriver.common.keys import Keys
        new_password.send_keys.assert_not_called()
        driver.execute_script.assert_called_once()
        new_submit.click.assert_not_called()
        submit.click.assert_not_called()
        new_user.send_keys.assert_not_called()

    def test_navigation_during_pause_never_resubmits_login(self):
        driver, username, password, submit, form = self.login_form()
        def pause(*_):
            driver.find_elements.return_value = []
            driver.current_url = 'https://firewall.example.test/prompt/centrally-managed-check?viewOnly'
        self.assertTrue(self.helpers['_appgate_submit_login'](
            driver, 'observer-test', 'synthetic-secret', before_submit=pause))
        submit.click.assert_not_called()

    def test_missing_username_does_not_submit_password_alone(self):
        driver, username, password, submit, form = self.login_form()
        form.find_elements.side_effect = None
        form.find_elements.return_value = []
        self.assertFalse(self.helpers['_appgate_submit_login'](driver, 'observer-test', 'synthetic-secret'))
        password.send_keys.assert_not_called()

    def test_ambiguous_fields_do_not_submit(self):
        driver, username, password, submit, form = self.login_form()
        form.find_elements.side_effect = None
        form.find_elements.return_value = [username, self.button()]
        with self.assertRaises(RuntimeError):
            self.helpers['_appgate_submit_login'](driver, 'observer-test', 'synthetic-secret')
        submit.click.assert_not_called()

    def test_no_ready_password_waits_without_submitting(self):
        driver = Mock()
        driver.find_elements.return_value = []
        self.assertFalse(self.helpers['_appgate_submit_login'](driver, 'observer-test', 'synthetic-secret'))

    def test_managed_prompt_selects_read_only_and_does_not_capture(self):
        button = self.button()
        driver = self.driver('/prompt/centrally-managed-check?viewOnly', prompt=button)
        self.assertFalse(self.helpers['_appgate_dashboard_ready'](driver))
        button.click.assert_called_once_with()
        selector = driver.find_elements.call_args.args[1]
        self.assertIn('Login Read-Only', selector)
        self.assertNotIn('Read-Write', selector)
        driver.get.assert_not_called()

    def test_welcome_dialog_is_dismissed_before_capture(self):
        button = self.button()
        driver = self.driver(prompt=button)
        self.assertFalse(self.helpers['_appgate_dashboard_ready'](driver))
        button.click.assert_called_once_with()
        selector = driver.find_elements.call_args.args[1]
        self.assertIn('FortiOS ', selector)
        self.assertIn("='OK'", selector)

    def test_disabled_prompt_is_not_clicked_or_captured(self):
        button = self.button(enabled=False)
        self.assertFalse(self.helpers['_appgate_dashboard_ready'](self.driver(prompt=button)))
        button.click.assert_not_called()

    def test_dashboard_without_prompts_is_ready(self):
        self.assertTrue(self.helpers['_appgate_dashboard_ready'](self.driver()))

    def test_login_or_other_page_is_not_dashboard(self):
        self.assertFalse(self.helpers['_appgate_dashboard_ready'](self.driver('/login')))
        self.assertFalse(self.helpers['_appgate_dashboard_ready'](
            self.driver(password=self.button())))

    def test_hidden_old_modal_does_not_block_dashboard(self):
        button = self.button(visible=False)
        self.assertTrue(self.helpers['_appgate_dashboard_ready'](self.driver(prompt=button)))
        button.click.assert_not_called()

    def test_collector_waits_without_repeated_navigation(self):
        function = next(node for node in self.tree.body if isinstance(node, ast.FunctionDef)
                        and node.name == 'gerar_print_appgate')
        gets = [node for node in ast.walk(function) if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute) and node.func.attr == 'get'
                and isinstance(node.func.value, ast.Name) and node.func.value.id == 'drv']
        self.assertEqual(len(gets), 1)
        self.assertIn('_appgate_dashboard_ready', ast.unparse(function))

    def test_status_menu_clicks_visible_item_once_without_navigation_reload(self):
        driver = self.driver()
        status = self.button()
        driver.find_elements.side_effect = lambda by, selector: (
            [status] if 'Status' in selector else [])
        self.assertTrue(self.helpers['_appgate_select_status'](driver))
        status.click.assert_called_once_with()
        driver.get.assert_not_called()

    def test_status_menu_handles_leaf_item_inside_sidebar(self):
        driver = self.driver()
        status = self.button()
        driver.find_elements.side_effect = lambda by, selector: (
            [status] if "not(*) and normalize-space(.)='Status'" in selector else [])
        self.assertTrue(self.helpers['_appgate_select_status'](driver))
        status.click.assert_called_once_with()

    def test_status_menu_does_not_click_ambiguous_or_disabled_items(self):
        for items in ([self.button(), self.button()], [self.button(enabled=False)]):
            driver = self.driver()
            driver.find_elements.side_effect = lambda by, selector: items if 'Status' in selector else []
            self.assertFalse(self.helpers['_appgate_select_status'](driver))
            for item in items:
                item.click.assert_not_called()

    def test_empty_dashboard_is_not_valid_status_content(self):
        driver = self.driver()
        driver.find_element.return_value.text = 'Dashboard Status Security Network'
        self.assertFalse(self.helpers['_appgate_status_content_ready'](driver))
        driver.find_element.return_value.text = 'Dashboard System Information Hostname Firmware Uptime CPU'
        self.assertTrue(self.helpers['_appgate_status_content_ready'](driver))

    def test_loaded_status_does_not_require_old_dashboard_route(self):
        for route in ('/ng/system/dashboard', '/ng/dashboard/status'):
            driver = self.driver(route)
            driver.find_element.return_value.text = 'System Information Hostname Firmware Uptime CPU'
            self.assertTrue(self.helpers['_appgate_status_content_ready'](driver))

    def test_status_rejects_login_form_and_non_application_routes(self):
        driver = self.driver(password=self.button())
        driver.find_element.return_value.text = 'System Information Hostname Firmware Uptime'
        self.assertFalse(self.helpers['_appgate_status_content_ready'](driver))
        driver = self.driver('/login')
        driver.find_element.return_value.text = 'System Information Hostname Firmware Uptime'
        self.assertFalse(self.helpers['_appgate_status_content_ready'](driver))

    def test_capture_selects_status_and_waits_for_content_before_screenshot(self):
        function = next(node for node in self.tree.body if isinstance(node, ast.FunctionDef)
                        and node.name == 'gerar_print_appgate')
        code = ast.unparse(function)
        self.assertLess(code.index('until(_appgate_select_status)'), code.index('until(_appgate_status_content_ready)'))
        self.assertLess(code.index('until(_appgate_status_content_ready)'), code.index('drv.save_screenshot'))

    def test_failure_capture_masks_fields_and_does_not_publish_report(self):
        with tempfile.TemporaryDirectory() as directory:
            self.helpers.update(Path=Path, __file__=str(Path(directory) / 'gps_print.py'))
            driver = self.driver('/prompt/centrally-managed-check?secret=never-export')
            result = self.helpers['_appgate_failure_diagnostic'](driver)
            self.assertIn('Etapa: aviso_fortimanager', result)
            self.assertNotIn('never-export', result)
            self.assertNotIn('firewall.example', result)
            driver.execute_script.assert_called_once()
            self.assertIn('visibility', driver.execute_script.call_args.args[0])
            self.assertEqual(Path(driver.save_screenshot.call_args.args[0]).parent, (Path(directory) / 'logs').resolve())

    def test_no_screenshot_when_field_masking_fails(self):
        driver = self.driver('/login', password=self.button())
        driver.execute_script.side_effect = RuntimeError('private details')
        result = self.helpers['_appgate_failure_diagnostic'](driver)
        self.assertIn('Etapa: tela_login', result)
        self.assertIn('indisponivel', result)
        self.assertNotIn('private details', result)
        driver.save_screenshot.assert_not_called()

    def test_failed_screenshot_does_not_claim_a_saved_image(self):
        with tempfile.TemporaryDirectory() as directory:
            self.helpers.update(Path=Path, __file__=str(Path(directory) / 'gps_print.py'))
            driver = self.driver()
            driver.save_screenshot.return_value = False
            result = self.helpers['_appgate_failure_diagnostic'](driver)
            self.assertIn('dashboard_nao_confirmado', result)
            self.assertIn('indisponivel', result)


if __name__ == '__main__':
    unittest.main()
