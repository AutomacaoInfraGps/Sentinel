"""Exercise the real template with synthetic data and no production imports."""
from pathlib import Path
from threading import Thread

from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server
from tests.replication_preview import app


def run():
    output = Path('output/replication_qa')
    output.mkdir(parents=True, exist_ok=True)
    server = make_server('127.0.0.1', 0, app)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={'width': 1440, 'height': 1000}, timezone_id='Asia/Tokyo')
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            url = f'http://127.0.0.1:{server.server_port}/replicacao'
            page.goto(url, wait_until='networkidle')
            assert page.locator('#replication-rows tr').count() == 4
            assert 'Erros operacionais informados na coleta: 1.' in page.locator('#replication-operational-alert').inner_text()
            assert 'incompleto' not in page.locator('.replication-page').inner_text()
            assert page.locator('#replication-operational-alert a').get_attribute('href') == '#replication-errors'
            assert page.locator('[data-state=""] strong').inner_text() == '3'
            page.locator('[data-state="problem"]').click()
            assert page.locator('#replication-rows tr').count() == 2
            page.locator('#replication-section').select_option('Destino')
            assert page.locator('#replication-rows tr').count() == 1
            page.locator('#replication-search').fill('not-found')
            assert page.locator('#replication-empty').is_visible()
            page.locator('#replication-search').fill('')
            page.locator('#replication-section').select_option('')
            page.locator('[data-state=""]').click()
            assert '0 / 4' in page.locator('#replication-rows').inner_text()
            for theme in ['light', 'dark']:
                page.locator(f'[data-theme-choice="{theme}"]').click()
                assert page.locator('html').get_attribute('data-sentinel-theme') == theme
                page.screenshot(path=str(output / f'desktop-{theme}.png'), full_page=True)
            for width in [768, 390]:
                page.set_viewport_size({'width': width, 'height': 900})
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.screenshot(path=str(output / f'mobile-{width}.png'), full_page=True)
            page.goto(url + '?naive=1', wait_until='networkidle')
            assert page.locator('#replication-time').inner_text() == '03/12/2026 às 09:13:47'
            assert page.locator('#replication-timezone').inner_text() == '(fuso não informado)'
            assert page.locator('#replication-age').inner_text() == ''
            assert page.locator('#replication-time').get_attribute('title') == '2026-12-03T09:13:47.792281'
            page.screenshot(path=str(output / 'friendly-date.png'), full_page=True)
            page.goto(url + '?invalid_date=1', wait_until='networkidle')
            assert page.locator('#replication-time').inner_text() == 'Data não reconhecida'
            page.goto(url + '?xss=1', wait_until='networkidle')
            assert page.locator('#replication-rows img').count() == 0
            assert '<img' in page.locator('#replication-rows').inner_text()
            page.goto(url + '?empty=1', wait_until='networkidle')
            assert page.locator('#replication-empty').is_visible()
            assert page.locator('[data-state="problem"] strong').inner_text() == '0'
            assert 'Sem resultado de coleta' in page.locator('.replication-errors').inner_text()
            assert page.locator('#replication-operational-alert').count() == 0
            page.goto(url, wait_until='networkidle')
            page.evaluate('document.querySelector("#replication-refresh").addEventListener("submit", e => e.preventDefault())')
            page.locator('#replication-refresh button').click()
            assert page.locator('#replication-refresh button').is_disabled()
            assert page.locator('.replication-spinner').is_visible()
            assert page.locator('.replication-spinner').evaluate('e => getComputedStyle(e).animationName') == 'replication-spin'
            page.screenshot(path=str(output / 'loading.png'), full_page=True)
            assert not errors, errors
            browser.close()
            print('Replication browser checks passed')
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


if __name__ == '__main__':
    run()
