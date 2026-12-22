from pathlib import Path
from types import SimpleNamespace
import unittest

from jinja2 import Environment, FileSystemLoader, select_autoescape

ROOT = Path(__file__).resolve().parents[2]


class RegionalAccessMenuTest(unittest.TestCase):
    def render(self, *, authenticated=True, admin=False, operator=False, full_view=False):
        environment = Environment(loader=FileSystemLoader(ROOT/'templates'), autoescape=select_autoescape())
        return environment.get_template('base.html').render(
            request=SimpleNamespace(endpoint='index'), sofia_enabled=False,
            current_user=SimpleNamespace(is_authenticated=authenticated, display_name='Synthetic User', id='synthetic'),
            sentinel_access={'access_admin':admin, 'operator':operator, 'corporate':False,
                             'full_view':full_view, 'allowed':set()},
            url_for=lambda endpoint, **kwargs: '/'+endpoint,
            csrf_token=lambda:'synthetic-csrf', get_flashed_messages=lambda **kwargs:[])

    def test_admin_has_shortcuts_in_desktop_user_menu_and_mobile_dropdown(self):
        html = self.render(admin=True, operator=True)
        self.assertEqual(html.count('href="/permissoes_regionais"'), 2)
        sidebar = html.index('id="user-menu"')
        mobile = html.index('id="mobileUserMenu"')
        self.assertLess(sidebar, html.index('href="/permissoes_regionais"', sidebar))
        self.assertLess(html.index('href="/permissoes_regionais"', sidebar), html.index('action="/logout"', sidebar))
        self.assertLess(mobile, html.index('href="/permissoes_regionais"', mobile))
        self.assertLess(html.index('href="/permissoes_regionais"', mobile), html.index('action="/logout"', mobile))

    def test_operator_or_full_view_alone_does_not_expose_management_link(self):
        for operator, full_view in ((False,False),(True,False),(False,True),(True,True)):
            with self.subTest(operator=operator, full_view=full_view):
                self.assertNotIn('href="/permissoes_regionais"', self.render(operator=operator, full_view=full_view))

    def test_anonymous_user_has_no_management_shortcut(self):
        self.assertNotIn('href="/permissoes_regionais"', self.render(authenticated=False, admin=True))


if __name__ == '__main__':
    unittest.main()
