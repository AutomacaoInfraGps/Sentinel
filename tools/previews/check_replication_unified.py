"""Browser checks with synthetic inventory and summary; no AD queries."""
from copy import deepcopy
import json
from pathlib import Path
from threading import Thread
from tempfile import TemporaryDirectory
from unittest.mock import patch

from flask import Flask, redirect, render_template, url_for
from jinja2 import ChoiceLoader, DictLoader
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from services import replication_details as reader
from services.replication_view import build_replication_view
from scripts.replicacao import collect_ad_health as collector
from tests.unit.replication_details_test import DOMAIN, worker_result


ROOT = Path(__file__).resolve().parents[2]


def main():
    with TemporaryDirectory() as temporary, patch.object(collector, 'invoke_worker', side_effect=worker_result):
        directory = Path(temporary)
        collector.collect(collector.parse_args(['--domain', DOMAIN, '--include-diagnostics']), directory)
        report = reader.read_report(directory / 'report.json')
    original = report['snapshot']['controllers'][0]
    report['snapshot']['controllers'] = [
        {**deepcopy(original), 'host': name+'.example.test', 'read_only': index >= 3}
        for index, name in enumerate(['sirius', 'algol']+[f'dc{number:02d}' for number in range(3, 36)])]
    report['snapshot']['finished_at'] = '2026-12-15T19:19:31+00:00'
    rows = []
    for dc in report['snapshot']['controllers']:
        name = dc['host'].split('.')[0]
        rows.append({'nome': name, 'tipo': 'Destino' if dc['read_only'] else 'Origem', 'delta': '02m:00s',
                     'falhas': 2 if name.lower() == 'sirius' else 0, 'parceiros': 10})
    report['snapshot']['summary'] = {'state': 'collected', 'value': {
        'timestamp': report['snapshot']['finished_at'], 'servidores': rows, 'erros_operacionais': []}}
    with patch.object(reader, 'read_report', return_value=report):
        projected = reader.load_replication_details()
    app = Flask(__name__, template_folder=str(ROOT / 'templates'), static_folder=str(ROOT / 'static'))
    app.secret_key = 'synthetic-preview-only'
    base = ('<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<style>body{font:14px Arial;margin:24px}button,input,select{font:inherit}[hidden]{display:none!important}</style>'
            '{% block extra_css %}{% endblock %}</head><body>{% block content %}{% endblock %}'
            '{% block extra_js %}{% endblock %}</body></html>')
    app.jinja_loader = ChoiceLoader([DictLoader({'base.html': base}), app.jinja_loader])
    app.jinja_env.globals['csrf_token'] = lambda: ''
    calls = {'request': 0, 'status': 0}

    @app.route('/replicacao')
    def page():
        return render_template('replicacao_simples.html', replication=build_replication_view({}, projected),
                               replication_details=projected, replication_status_url='/api/replicacao/coleta')

    @app.route('/atualizar', methods=['POST'])
    def executar_replicacao_direto():
        calls['request'] += 1
        return redirect(url_for('page', coleta=1))

    @app.route('/api/replicacao/coleta')
    def status():
        calls['status'] += 1
        return {'active': calls['status'] < 2}

    server = make_server('127.0.0.1', 0, app)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    output = ROOT / 'output/replicacao-integracao'
    output.mkdir(exist_ok=True)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='msedge', headless=True)
            page = browser.new_page(viewport={'width': 1600, 'height': 1000}, timezone_id='Asia/Tokyo')
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(f'http://127.0.0.1:{server.server_port}/replicacao')
            records = page.locator('#replication-rows > tr:not(.replication-expanded)')
            assert records.count() == 35, records.count()
            page.locator('#replication-section').select_option('Origem')
            assert records.count() == 3
            page.locator('#replication-section').select_option('')
            page.locator('#replication-search').fill('sirius')
            assert records.count() == 1
            assert records.first.locator('td').nth(2).locator('.is-error').count() == 1
            assert '16:19' in page.locator('#replication-time').inner_text()
            page.locator('#replication-search').fill('algol')
            page.locator('.replication-expand').click()
            assert page.locator('.replication-card-grid:visible > article').count() == 4
            assert page.locator('.replication-partners').count() == 0
            page.screenshot(path=str(output / 'integracao-simulada.png'))
            page.locator('#replication-refresh button').click()
            page.wait_for_url(lambda url: 'coleta=' not in url, timeout=15000)
            assert calls == {'request': 1, 'status': 2}, calls
            assert records.count() == 35
            page.set_viewport_size({'width': 390, 'height': 844})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert not errors, errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)
    print('Browser: 35 DCs sem duplicacao, 3 origens, falha preservada, data Brasilia, cards, mobile e atualizacao assincrona aprovados.')


if __name__ == '__main__':
    main()
