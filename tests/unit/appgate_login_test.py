import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
import tempfile
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[2]


class AppGateLoginTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tree = ast.parse((ROOT / 'gps_print.py').read_text(encoding='utf-8-sig'))
        nodes = [node for node in cls.tree.body if isinstance(node, ast.FunctionDef)
                 and node.name in {'_appgate_post_login_prompt', '_appgate_dashboard_ready',
                                   '_appgate_failure_diagnostic'}]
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
