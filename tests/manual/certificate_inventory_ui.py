"""Offline browser regression for the real certificate template, CSS and JS."""

import json
from pathlib import Path

from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader
from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[2]


def main():
    shell = '''<!doctype html><html><head><meta charset="utf-8">
<style>*{box-sizing:border-box}body{margin:0;padding:16px;font:14px Arial}
[hidden]{display:none!important}button,input,select{font:inherit}</style>
{% block extra_css %}{% endblock %}</head><body>{% block content %}{% endblock %}
{% block extra_js %}{% endblock %}</body></html>'''
    env = Environment(loader=ChoiceLoader([DictLoader({'base.html': shell}),
                                           FileSystemLoader(ROOT / 'templates')]), autoescape=True)
    env.globals['url_for'] = lambda endpoint, **kw: (
        '/static/' + kw['filename'] if endpoint == 'static' else '/api/' + endpoint)
    records = []
    for index, status in enumerate(('expired', 'valid', 'unknown')):
        records.append(dict(status=status, name='Synthetic-' + str(index), subject='CN=Synthetic-' + str(index),
                            issuer='CN=Synthetic CA', issuer_name='Synthetic CA', issuer_fields=[],
                            thumbprint='A' * 64, expiration_iso='' if status == 'unknown' else f'202{index + 5}-01-01T00:00:00+00:00',
                            expiration_date='01/01/2025', expiration_time='00:00:00 UTC',
                            relative='Synthetic date', notAfter=''))
    inventory = {'state': 'ready', 'certificates': records, 'updated_at': 'Synthetic capture'}
    html = env.get_template('validade_certificados.html').render(inventory=inventory)
    fragment = env.get_template('components/certificate_inventory.html').render(inventory=inventory)
    mode = {'refresh': 'success'}
    requests = []
    errors = []

    def route_request(route):
        path = route.request.url.split('sentinel-preview.test')[-1]
        if path == '/':
            route.fulfill(content_type='text/html', body=html)
        elif path.startswith('/static/'):
            asset = ROOT / path.lstrip('/')
            route.fulfill(content_type='text/css' if path.endswith('.css') else 'application/javascript',
                          body=asset.read_text(encoding='utf-8'))
        elif path == '/api/api_certificados_refresh':
            requests.append(route.request.method)
            if mode['refresh'] == 'error':
                route.fulfill(status=503, json={'status': 'error', 'message': 'Synthetic failure'})
            else:
                route.fulfill(json={'status': 'success', 'html': fragment})
        elif path == '/api/api_certificados_logs':
            route.fulfill(json={'events': [{'status': 'success', 'timestamp': '2026-01-01T00:00:00Z',
                                           'time': 'Synthetic time', 'title': 'Synthetic event',
                                           'description': 'No external collection'}]})
        else:
            route.abort()

    with sync_playwright() as p:
        browser = p.chromium.launch(channel='msedge', headless=True)
        try:
            page = browser.new_page(viewport={'width': 1440, 'height': 1000})
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.route('**/*', route_request)
            page.goto('http://sentinel-preview.test/')
            count = page.locator('[data-certificate-count]')
            expect(count).to_have_text('Exibindo 3 de 3')
            page.locator('[data-certificate-status]').select_option('expired')
            expect(count).to_have_text('Exibindo 1 de 3')
            refresh = page.locator('[data-certificate-refresh]')
            refresh.click()
            expect(page.locator('[data-certificate-feedback]')).to_have_attribute('data-state', 'success')
            expect(page.locator('[data-certificate-status]')).to_have_value('expired')
            expect(count).to_have_text('Exibindo 1 de 3')
            before = page.locator('[data-certificate-inventory]').inner_html()
            mode['refresh'] = 'error'
            refresh.click()
            expect(page.locator('[data-certificate-feedback]')).to_have_text('Synthetic failure')
            expect(refresh).to_be_enabled()
            assert page.locator('[data-certificate-inventory]').inner_html() == before
            page.locator('[data-certificate-search]').fill('missing synthetic name')
            expect(count).to_have_text('Exibindo 0 de 3')
            page.locator('[data-certificate-reset]').click()
            expect(count).to_have_text('Exibindo 3 de 3')
            page.locator('[data-certificate-order]').select_option('desc')
            assert page.locator('[data-certificate-list] > li').first.get_attribute('data-status') == 'valid'
            page.locator('[data-certificate-logs] > summary').click()
            expect(page.locator('[data-certificate-log-list]')).to_contain_text('Synthetic event')
            output = ROOT / 'output/pr-batch-ui/certificates'
            output.mkdir(parents=True, exist_ok=True)
            for name, width in (('desktop', 1440), ('mobile', 390)):
                page.set_viewport_size({'width': width, 'height': 1000})
                page.locator('.certificate-entry > summary').first.click()
                assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                page.screenshot(path=str(output / (name + '.png')), full_page=True)
            assert requests == ['POST', 'POST']
            assert not errors, errors
            print(json.dumps({'status': 'OK', 'external_collection': False,
                              'scenarios': ['filters', 'sort', 'refresh', 'failure preservation', 'history',
                                            'desktop', 'mobile']}))
        finally:
            browser.close()


if __name__ == '__main__':
    main()
