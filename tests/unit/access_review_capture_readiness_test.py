"""Valida espera limitada e a rotina compartilhada de captura sem acessar sistemas."""
import ast
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import Mock, patch

SRC = Path(__file__).resolve().parents[2] / 'services/access_review_v1/automation/src'
sys.path.insert(0,str(SRC))
import windows_evidence
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError


class CaptureReadinessTest(unittest.TestCase):
    @patch.object(windows_evidence.time, 'sleep')
    def test_background_polling_does_not_hold_capture_for_default_timeout(self, sleep):
        page = Mock()
        page.wait_for_load_state.side_effect = PlaywrightTimeoutError('synthetic timeout')
        windows_evidence.settle_page(page)
        page.wait_for_load_state.assert_called_once_with('networkidle', timeout=4000)
        sleep.assert_called_once_with(.5)

    @patch.object(windows_evidence.time, 'sleep')
    def test_connection_failure_is_not_treated_as_a_loaded_page(self, sleep):
        page = Mock()
        page.wait_for_load_state.side_effect = RuntimeError('closed page')
        with self.assertRaises(RuntimeError):
            windows_evidence.settle_page(page)
        sleep.assert_not_called()

    @patch.object(windows_evidence.time, 'sleep')
    def test_shorter_settling_preserves_background_polling_limit(self, sleep):
        for timeout in (500,2000):
            page = Mock()
            page.wait_for_load_state.side_effect = PlaywrightTimeoutError('polling')
            windows_evidence.settle_page(page,network_idle_timeout=timeout,pause=.25)
            page.wait_for_load_state.assert_called_once_with('networkidle',timeout=timeout)
            sleep.assert_called_with(.25)

    def test_login_advances_on_authenticated_controls_not_full_page_load(self):
        for area,name in [('linux','login_zabbix'),('admanager','login')]:
            with self.subTest(area=area):
                tree = ast.parse((SRC/f'auditoria_{area}_web.py').read_text(encoding='utf-8'))
                function = next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name==name)
                page,button = Mock(),Mock()
                scope = {'re':re,'first_visible':Mock(),'visible':Mock(return_value=button),
                         'wait_until_logged_in':Mock(),'text_control':Mock()}
                exec(compile(ast.Module(body=[function],type_ignores=[]),'<login-test>','exec'),scope)
                scope[name](page,'https://test.invalid','synthetic-user','synthetic-password')
                button.click.assert_called_once_with(no_wait_after=True)
                page.wait_for_load_state.assert_not_called()
                if area=='linux':
                    page.locator.return_value.wait_for.assert_called_once_with(state='hidden',timeout=20_000)
                    scope['wait_until_logged_in'].assert_called_once()
                else:
                    scope['text_control'].assert_called_once_with(page,'Directory/Application Settings',timeout_seconds=25)

    def test_all_web_collectors_use_shared_capture_and_settling(self):
        for name in ('linux','admanager','firewalls'):
            source = (SRC/f'auditoria_{name}_web.py').read_text(encoding='utf-8')
            self.assertIn('from windows_evidence import capture_monitor, settle_page',source)
            self.assertIn('settle_page(page',source)
        source = windows_evidence.SCRIPT.read_text(encoding='utf-8-sig')
        self.assertLess(source.index('::SetCursorPos('),source.index('Start-Sleep -Milliseconds 600'))
        self.assertLess(source.index('::SetCursorPos('),source.index('$graphics.CopyFromScreen'))

    def test_firewall_transitions_wait_longer_but_later_regions_remain_short(self):
        tree = ast.parse((SRC/'auditoria_firewalls_web.py').read_text(encoding='utf-8'))
        functions = [n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in {'settle','open_device'}]
        scope = {'settle_page':Mock(),'device_search':Mock(),'time':Mock()}
        exec(compile(ast.Module(body=functions,type_ignores=[]),'<firewall-waits>','exec'),scope)
        page,frame,item = Mock(),Mock(),Mock()
        page.frames=[frame]
        frame.get_by_text.return_value.count.return_value=1
        frame.get_by_text.return_value.nth.return_value=item
        item.bounding_box.return_value={'x':300}
        scope['settle'](page)
        scope['settle_page'].assert_called_with(page,network_idle_timeout=2000,pause=1.75)
        for first,pause in [(True,1.75),(False,.25)]:
            scope['open_device'](page,'REGIONAL-TESTE',first=first)
            scope['settle_page'].assert_called_with(page,network_idle_timeout=2000,pause=pause)


if __name__ == '__main__':
    unittest.main()
