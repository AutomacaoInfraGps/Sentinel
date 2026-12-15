"""Testes locais sintéticos, sem configurações nem acessos corporativos."""
import ast
import importlib.util
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import zipfile
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / 'services/access_review_v1/automation/src'
sys.path.insert(0, str(SRC))
previous_home = os.environ.get('SENTINEL_ACCESS_REVIEW_HOME')
os.environ['SENTINEL_ACCESS_REVIEW_HOME'] = tempfile.gettempdir()
import paginated_users
import render_auditoria_linux as render
if previous_home is None:
    os.environ.pop('SENTINEL_ACCESS_REVIEW_HOME', None)
else:
    os.environ['SENTINEL_ACCESS_REVIEW_HOME'] = previous_home


class DynamicAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(channel='msedge', headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def test_pages_and_scroll_cover_every_user(self):
        page = self.browser.new_page(viewport={'width': 1000, 'height': 500})
        page.set_content('''<style>td{height:50px}</style><div style="height:230px;overflow:auto"><table>
            <thead><tr><th>Login</th><th>Role</th></tr></thead><tbody></tbody></table></div>
            <button aria-label="Next page" onclick="n++;draw()">Next</button>
            <script>let n=1;function draw(){document.querySelector('tbody').innerHTML=Array.from({length:12},(_,i)=>`<tr><td>u${n}-${i}</td><td>Viewer</td></tr>`).join('');document.querySelector('button').disabled=n===4;}draw();</script>''')
        def extract(table):
            return table.evaluate("e=>[...e.querySelectorAll('tbody tr')].map(r=>({Login:r.cells[0].innerText,Role:r.cells[1].innerText}))")
        seen = set()
        def capture(page, path, **kwargs):
            seen.update(page.locator('tbody tr').evaluate_all("rows=>rows.filter(r=>{let b=r.getBoundingClientRect(),p=r.closest('div').getBoundingClientRect();return b.top>=p.top&&b.bottom<=p.bottom}).map(r=>r.cells[0].innerText)"))
        try:
            rows, images = paginated_users.collect_users(page, lambda: page.locator('table'), extract, capture, Path(tempfile.gettempdir()), 'p005')
            self.assertEqual(len(rows), 48)
            self.assertEqual(len(seen), 48)
            self.assertGreater(len(images), 4)
        finally:
            page.close()

    def test_login_does_not_wait_for_unrelated_dashboard_resource(self):
        import re
        import time
        for area,login_name in [('linux','login_zabbix'),('admanager','login')]:
            with self.subTest(area=area):
                tree = ast.parse((SRC/f'auditoria_{area}_web.py').read_text(encoding='utf-8'))
                names = {'visible','first_visible','wait_until_logged_in','text_control',login_name}
                functions = [node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name in names]
                scope = {'re':re,'time':time}
                exec(compile(ast.Module(body=functions,type_ignores=[]),'<synthetic-login>','exec'),scope)
                page = self.browser.new_page()
                pending = []
                def route_request(route):
                    if route.request.url.endswith('/slow-image'):
                        pending.append(route)
                        return
                    html = ('<nav class="sidebar-nav"><a href="?action=logout">Logout</a>'
                            '<button>Directory/Application Settings</button></nav><img src="/slow-image">') if '/dashboard' in route.request.url else (
                            '<form action="/dashboard"><input name="name" type="text" autocomplete="username">'
                            '<input name="password" type="password"><button type="submit">Sign in</button></form>')
                    route.fulfill(content_type='text/html',body=html)
                page.route('https://synthetic.test/**',route_request)
                try:
                    page.goto('https://synthetic.test/login',wait_until='domcontentloaded')
                    started = time.monotonic()
                    scope[login_name](page,'https://synthetic.test/login','test-user','test-password')
                    self.assertLess(time.monotonic()-started,5)
                    self.assertTrue(page.locator('.sidebar-nav').is_visible())
                    self.assertFalse(page.evaluate("document.querySelector('img').complete"))
                finally:
                    for route in pending:
                        route.abort()
                    page.close()

    def test_firewall_names_and_marker(self):
        source = ast.parse((SRC / 'auditoria_firewalls_web.py').read_text(encoding='utf-8'))
        fn = next(n for n in source.body if isinstance(n, ast.FunctionDef) and n.name == 'discover_devices')
        import time
        scope = {'time': time}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), '<synthetic>', 'exec'), scope)
        page = self.browser.new_page(viewport={'width': 1000, 'height': 500})
        names = ['Filial sem prefixo', 'Outro-nome 02', 'FGT_ANTIGO']
        page.set_content('<div style="position:absolute;left:260px;top:90px;width:200px;height:100px;overflow:auto">' + ''.join(f'<div style="height:40px"><span>{n}</span></div>' for n in names + ['NAO_INTEGRADOS (1)', 'NAO_COLETAR']) + '</div>')
        try:
            self.assertEqual(scope['discover_devices'](page), names)
        finally:
            page.close()

    def test_zabbix_opens_users_without_menus_or_full_page_load(self):
        import time
        from urllib.parse import urljoin
        tree = ast.parse((SRC/'auditoria_linux_web.py').read_text(encoding='utf-8'))
        names = {'visible','first_visible','open_zabbix_users'}
        functions = [node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name in names]
        scope = {'time':time,'urljoin':urljoin}
        exec(compile(ast.Module(body=functions,type_ignores=[]),'<zabbix-users-test>','exec'),scope)
        page = self.browser.new_page()
        pending,requests = [],[]
        def respond(route):
            url = route.request.url
            requests.append(url)
            if url.endswith('/slow-resource'):
                pending.append(route)
                return
            html = '<nav>Menu recolhido</nav>'
            if 'action=user.list' in url:
                html += '<table class="list-table"><tr><td>Usuario sintetico</td></tr></table><img src="slow-resource">'
            route.fulfill(content_type='text/html',body=html)
        page.route('https://synthetic.test/**',respond)
        try:
            page.goto('https://synthetic.test/zabbix/zabbix.php?action=dashboard.view',wait_until='domcontentloaded')
            started = time.monotonic()
            scope['open_zabbix_users'](page)
            self.assertLess(time.monotonic()-started,3)
            self.assertEqual(page.url,'https://synthetic.test/zabbix/zabbix.php?action=user.list')
            self.assertTrue(page.locator('table.list-table').is_visible())
            self.assertFalse(page.evaluate("document.querySelector('img').complete"))
            self.assertEqual(sum('action=user.list' in url for url in requests),1)
        finally:
            for route in pending:
                route.abort()
            page.close()

    def test_first_firewall_region_waits_for_animated_admin_menu(self):
        import re
        import time
        from unittest.mock import Mock
        tree = ast.parse((SRC/'auditoria_firewalls_web.py').read_text(encoding='utf-8'))
        function = next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='open_device_administrators')
        settle = Mock()
        scope = {'re':re,'time':time,'settle':settle}
        exec(compile(ast.Module(body=[function],type_ignores=[]),'<firewall-menu>','exec'),scope)
        page = self.browser.new_page(viewport={'width':1200,'height':800})
        try:
            page.set_content('''<style>button{position:absolute;left:620px;top:60px}#admins{top:100px}</style>
                <script>
                setTimeout(()=>{
                    const system=document.createElement('button');system.textContent='System';
                    system.onclick=()=>setTimeout(()=>{
                        const admins=document.createElement('button');admins.id='admins';admins.textContent='Administrators';
                        admins.onclick=()=>document.body.dataset.page='administrators';document.body.append(admins);
                    },250);
                    document.body.append(system);
                },250);
                </script>''')
            scope['open_device_administrators'](page)
            self.assertEqual(page.locator('body').get_attribute('data-page'),'administrators')
            self.assertEqual(settle.call_count,2)
        finally:
            page.close()

    def test_grafana_header_alignment_uses_two_captures_without_missing_rows(self):
        page = self.browser.new_page(viewport={'width': 1100, 'height': 800})
        page.set_content('''<style>body{margin:0}header{position:fixed;top:0;height:50px;width:100%;background:white;z-index:2}
            main{padding-top:50px}h1{height:190px;margin:0}table{border-collapse:collapse;width:100%}
            th{height:36px;padding:0}td{height:43px;padding:0}</style>
            <header>Navigation</header><main><h1>Users and access</h1><table><thead><tr><th>Login</th><th>Role</th></tr></thead>
            <tbody>''' + ''.join(f'<tr><td>u{i}</td><td>Viewer</td></tr>' for i in range(26)) + '</tbody></table></main>')
        positions, seen = [], set()
        def extract(table):
            return table.evaluate("e=>[...e.querySelectorAll('tbody tr')].map(r=>({Login:r.cells[0].innerText,Role:r.cells[1].innerText}))")
        def capture(page, path, **kwargs):
            positions.append(page.locator('thead').bounding_box()['y'])
            seen.update(page.locator('tbody tr').evaluate_all("rows=>rows.filter(r=>{let b=r.getBoundingClientRect();return b.top>=50&&b.bottom<=innerHeight}).map(r=>r.cells[0].innerText)"))
        try:
            rows, images = paginated_users.collect_users(page, lambda: page.locator('table'), extract, capture,
                                                         Path(tempfile.gettempdir()), 'p023', align_header=True)
            self.assertAlmostEqual(positions[0], 50, delta=1)
            self.assertEqual(len(images), 2)
            self.assertEqual(len(rows), 26)
            self.assertEqual(seen, {f'u{i}' for i in range(26)})
        finally:
            page.close()

    def test_docx_includes_every_dynamic_image(self):
        w, a, wp, r = render.W, render.A, render.WP, render.R
        document = ET.Element(f'{{{w}}}document')
        body = ET.SubElement(document, f'{{{w}}}body')
        for i in range(25):
            p = ET.SubElement(body, f'{{{w}}}p')
            if i in (5, 23, 24):
                run = ET.SubElement(p, f'{{{w}}}r')
                drawing = ET.SubElement(run, f'{{{w}}}drawing')
                ET.SubElement(drawing, f'{{{wp}}}extent', {'cx':'1','cy':'1'})
                ET.SubElement(drawing, f'{{{a}}}blip', {f'{{{r}}}embed':f'r{i}'})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            model = path / 'model.docx'
            with zipfile.ZipFile(model, 'w') as archive:
                archive.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
                archive.writestr('word/document.xml', ET.tostring(document))
                archive.writestr('word/_rels/document.xml.rels', f'<Relationships xmlns="{render.REL}"/>')
            png = b'\x89PNG\r\n\x1a\n' + struct.pack('>I', 13) + b'IHDR' + struct.pack('>II', 100, 100)
            for i in range(7):
                (path / f'p005_{i+1}.png').write_bytes(png)
            for i in range(9):
                (path / f'p023_{i+1}.png').write_bytes(png)
            data = path / 'data.json'
            data.write_text(json.dumps({'evidencias':{'zabbix':[f'p005_{i+1}.png' for i in range(7)],'grafana':[f'p023_{i+1}.png' for i in range(9)]}}))
            # Este teste valida imagens; as tabelas são verificadas separadamente pelo renderer.
            original = render.update_user_table
            # Cria duas tabelas mínimas para o fluxo de atualização.
            for _ in range(2):
                ET.SubElement(body, f'{{{w}}}tbl')
            with zipfile.ZipFile(model, 'w') as archive:
                archive.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
                archive.writestr('word/document.xml', ET.tostring(document))
                archive.writestr('word/_rels/document.xml.rels', f'<Relationships xmlns="{render.REL}"/>')
            try:
                render.update_user_table = lambda *args: 1
                result = render.render(model, path, path/'result.docx', data)
                self.assertEqual(result['posicoes_preenchidas'], 16)
                with zipfile.ZipFile(path/'result.docx') as archive:
                    xml = ET.fromstring(archive.read('word/document.xml'))
                    relationships = ET.fromstring(archive.read('word/_rels/document.xml.rels'))
                    targets = {item.get('Id'): item.get('Target', '') for item in relationships}
                    # A identidade visual também contém imagem; conte somente as evidências.
                    evidence = [targets.get(item.get(f'{{{r}}}embed'), '') for item in xml.findall('.//a:blip', render.NS)
                                if targets.get(item.get(f'{{{r}}}embed'), '').startswith('media/auditoria_linux_')]
                    self.assertEqual(len(evidence), 16)
                    self.assertEqual(set(evidence), {f'media/auditoria_linux_{slot}.png' for slot in result['capturas']})
            finally:
                render.update_user_table = original


if __name__ == '__main__':
    unittest.main()
