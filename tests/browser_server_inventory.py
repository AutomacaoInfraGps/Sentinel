"""Browser checks against tests.server_inventory_preview, synthetic endpoints only."""

from pathlib import Path
import json

from playwright.sync_api import sync_playwright


def run():
    output = Path(__file__).resolve().parents[1] / 'output' / 'server_inventory_qa'
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={'width': 1440, 'height': 1000})
        errors = []
        hardware_requests = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('request', lambda request: hardware_requests.append(request.url) if request.url.endswith('/hardware') else None)
        page.goto('http://127.0.0.1:5017/servidores', wait_until='networkidle')
        assert page.locator('#inventory-rows tr').count() == 6
        assert not hardware_requests
        page.locator('#searchInput').fill('orion')
        assert page.locator('#inventory-rows tr').count() == 1
        page.locator('#searchInput').fill('')
        page.locator('#inventory-status').select_option('offline')
        assert page.locator('#inventory-rows tr').count() == 1
        page.locator('#inventory-status').select_option('')
        page.locator('#inventory-regional').select_option('REG_CAMPINAS')
        assert page.locator('#inventory-rows tr').count() == 2
        page.locator('#inventory-regional').select_option('')
        page.get_by_role('button', name='Atlas', exact=True).click()
        assert not hardware_requests
        page.locator('#hardware-load').click()
        page.wait_for_function("document.querySelector('#hardware-facts').textContent.includes('32 GiB')")
        assert len(hardware_requests) == 1
        assert page.locator('#hardware-disks progress').count() == 2
        assert 'Bitdefender identificado' in page.locator('#hardware-protection').inner_text()
        page.locator('#inventory-reload').click()
        page.wait_for_function("!document.querySelector('#inventory-reload').disabled")
        assert len(hardware_requests) == 1
        page.route('**/hardware', lambda route: route.fulfill(status=500, json={'success': False}))
        page.locator('#hardware-load').click()
        page.wait_for_function("document.querySelector('#details-status').textContent.includes('Falha')")
        assert '32 GiB' in page.locator('#hardware-facts').inner_text()
        page.unroute('**/hardware')
        page.route('**/hardware', lambda route: route.fulfill(json={
            'success': True, 'hardware': {'cpu': {'model': '<img src=x onerror=alert(1)>'}, 'memoria_gib': 0},
        }))
        page.locator('#hardware-load').click()
        page.wait_for_function("document.querySelector('#hardware-facts').textContent.includes('0 GiB')")
        assert page.locator('#hardware-facts img').count() == 0
        page.unroute('**/hardware')
        page.locator('#hardware-load').click()
        page.wait_for_function("document.querySelector('#hardware-facts').textContent.includes('32 GiB')")
        for theme in ('light', 'dark'):
            page.evaluate('(theme) => document.documentElement.dataset.sentinelTheme = theme', theme)
            page.screenshot(path=str(output / f'desktop-{theme}.png'), full_page=True)
        for width in (768, 390):
            page.set_viewport_size({'width': width, 'height': 900})
            page.wait_for_timeout(600)
            page.evaluate('window.scrollTo(0, 0)')
            page.screenshot(path=str(output / f'mobile-{width}.png'), full_page=True)
            overflow = page.evaluate("""() => [...document.querySelectorAll('body *')]
                .filter(e => e.getBoundingClientRect().right > innerWidth + 1
                    && !e.closest('.inventory-table-scroll'))
                .slice(0, 10).map(e => [e.tagName, e.className, Math.round(e.getBoundingClientRect().right)])""")
            metrics = page.evaluate("""() => [...document.querySelectorAll('html,body,.content-wrapper,.main-container,.inventory-layout,.inventory-list,.inventory-table-scroll,.sidebar')].map(e => [e.tagName,e.className,e.clientWidth,e.scrollWidth,getComputedStyle(e).overflowX,getComputedStyle(e).position])""")
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), f'page overflow at {width}: {overflow} {metrics}'
        assert not errors, errors
        browser.close()
    print(json.dumps({'browser_checks': 'passed', 'screenshots': str(output)}))


if __name__ == '__main__':
    run()
