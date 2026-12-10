"""Run one AppGate capture with an aggregate, credential-free browser trace."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]

INSTALL_TRACE = r'''
if (window.__sentinelAppgateTrace) return;
const expectedUser = arguments[0], expectedPassword = arguments[1];
const events = [];
try { sessionStorage.removeItem('sentinel_appgate_trace'); } catch (_) {}
const add = event => {
    if (events.length < 100) events.push(event);
    // Only sanitized flags survive navigation; never retain request/response bodies.
    try { sessionStorage.setItem('sentinel_appgate_trace', JSON.stringify(events)); } catch (_) {}
};
window.__sentinelAppgateTrace = () => events.slice();
window.addEventListener('error', () => add({event: 'browser_error'}));
window.addEventListener('unhandledrejection', () => add({event: 'promise_error'}));
const originalOpen = XMLHttpRequest.prototype.open;
const originalSend = XMLHttpRequest.prototype.send;
const targets = new WeakMap();
XMLHttpRequest.prototype.open = function(method, url, ...rest) {
    const target = new URL(url, location.href);
    if (target.origin === location.origin &&
        ['/logincheck', '/fabric-logincheck'].includes(target.pathname)) {
        targets.set(this, target.pathname === '/logincheck' ? 'logincheck' : 'fabric_logincheck');
    } else {
        targets.delete(this);
    }
    return originalOpen.call(this, method, url, ...rest);
};
XMLHttpRequest.prototype.send = function(body) {
    const endpoint = targets.get(this);
    if (endpoint) {
        const fields = typeof body === 'string' ? new URLSearchParams(body) : null;
        add({event: 'login_request', endpoint,
            user_matches: fields ? fields.get('username') === expectedUser : false,
            password_matches: fields ? fields.get('secretkey') === expectedPassword : false,
            token_present: fields ? fields.has('token_code') : false,
            token_nonempty: fields ? Boolean(fields.get('token_code')) : false,
            two_factor_present: fields ? fields.has('auth_two_factor') : false});
        this.addEventListener('error', () => add({event: 'network_error', endpoint}));
        this.addEventListener('timeout', () => add({event: 'network_timeout', endpoint}));
        this.addEventListener('abort', () => add({event: 'network_abort', endpoint}));
        this.addEventListener('loadend', () => {
            const event = {event: 'login_response', endpoint, http_status: this.status};
            try {
                const text = this.responseText || '';
                event.auth_failure = /authentication failure/i.test(text);
                // Extract numeric return codes only, never retain the response text.
                const code = text.match(/\b(?:ret|code|result|status)["']?\s*[:=]\s*(-?\d+)\b/i)
                    || text.match(/^\s*(-?\d+)\s*$/);
                if (code) event.return_code = Number(code[1]);
            } catch (_) {}
            add(event);
        });
    }
    return originalSend.call(this, body);
};
'''

READ_TRACE = r'''
const path = location.pathname;
let stage = 'other';
if (path.startsWith('/prompt/centrally-managed-check')) stage = 'manager_prompt';
else if (path.includes('/ng/system/dashboard/')) stage = 'dashboard';
else if (document.querySelector('#secretkey')) stage = 'login';
let stored = [];
try { stored = JSON.parse(sessionStorage.getItem('sentinel_appgate_trace') || '[]'); } catch (_) {}
return {
    stage,
    auth_failure: /authentication failure/i.test(document.body ? document.body.innerText : ''),
    events: window.__sentinelAppgateTrace ? window.__sentinelAppgateTrace() : stored
};
'''

EVENTS = frozenset({
    'browser_error', 'promise_error', 'login_request', 'login_response',
    'network_error', 'network_timeout', 'network_abort',
})
FLAGS = ('user_matches', 'password_matches', 'token_present', 'token_nonempty',
         'two_factor_present', 'auth_failure')


def sanitize_trace(value):
    """Do not trust arbitrary values returned by browser JavaScript."""
    value = value if isinstance(value, dict) else {}
    result = {'stage': value.get('stage') if value.get('stage') in {
        'other', 'manager_prompt', 'dashboard', 'login',
    } else 'unknown', 'auth_failure': value.get('auth_failure') is True, 'events': []}
    for event in (value.get('events') or [])[:100]:
        if not isinstance(event, dict) or event.get('event') not in EVENTS:
            continue
        clean = {'event': event['event']}
        if event.get('endpoint') in {'logincheck', 'fabric_logincheck'}:
            clean['endpoint'] = event['endpoint']
        for key in FLAGS:
            if isinstance(event.get(key), bool):
                clean[key] = event[key]
        for key, lower, upper in (('http_status', 0, 599), ('return_code', -99999, 99999)):
            number = event.get(key)
            if type(number) is int and lower <= number <= upper:
                clean[key] = number
        result['events'].append(clean)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--visible', action='store_true', help='Show Edge without manual login pauses.')
    parser.add_argument('--manual-login', action='store_true',
                        help='Show Edge and observe one manually typed login; do not autofill or submit.')
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    import gps_print
    from selenium import webdriver

    report = {'started_at_utc': datetime.now(timezone.utc).isoformat(),
              'result': 'not_started', 'input_mode': 'manual' if args.manual_login else 'automatic',
              'snapshots': []}
    original_edge = webdriver.Edge
    original_submit = gps_print._appgate_submit_login
    original_ready = gps_print._appgate_dashboard_ready
    seen = set()

    def collect(driver):
        try:
            snapshot = sanitize_trace(driver.execute_script(READ_TRACE))
            key = json.dumps(snapshot, sort_keys=True)
            if key not in seen and len(report['snapshots']) < 100:
                seen.add(key)
                report['snapshots'].append(snapshot)
            return snapshot
        except Exception:
            report['trace_read_failed'] = True

    def create_edge(*positional, **named):
        driver = original_edge(*positional, **named)
        original_quit = driver.quit
        def quit_with_trace():
            try:
                collect(driver)
            finally:
                original_quit()
        driver.quit = quit_with_trace
        report['browser_version'] = str(driver.capabilities.get('browserVersion', '')).split(' ')[0]
        return driver

    def submit(driver, username, password, before_submit=None):
        driver.execute_script(INSTALL_TRACE, username, password)
        collect(driver)
        try:
            if args.manual_login:
                from selenium.common.exceptions import StaleElementReferenceException
                from selenium.webdriver.support.ui import WebDriverWait
                print('No Edge: digite usuario e senha manualmente e envie UMA vez.', flush=True)
                print('Nao digite a senha neste terminal. Os avisos seguintes serao tratados pelo coletor.', flush=True)
                def manual_ready(browser):
                    snapshot = collect(browser) or {}
                    if snapshot.get('auth_failure') and any(
                        event['event'] == 'login_response' for event in snapshot.get('events', [])
                    ):
                        raise RuntimeError('Tentativa manual recusada; nao repetir nesta execucao.')
                    return original_ready(browser)
                WebDriverWait(driver, 180, ignored_exceptions=(StaleElementReferenceException,)).until(manual_ready)
                return True
            return original_submit(driver, username, password, before_submit)
        finally:
            collect(driver)

    def ready(driver):
        collect(driver)
        return original_ready(driver)

    original_add_argument = webdriver.EdgeOptions.add_argument
    def add_argument(options, argument):
        if not ((args.visible or args.manual_login) and argument.startswith('--headless')):
            original_add_argument(options, argument)

    directory = ROOT / 'logs'
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / ('appgate-selenium-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.json')
    try:
        with tempfile.TemporaryDirectory(prefix='appgate-trace-') as profile, \
                patch.object(gps_print, 'PUBLIC_BASE', Path(profile)), \
                patch.object(webdriver, 'Edge', create_edge), \
                patch.object(webdriver.EdgeOptions, 'add_argument', add_argument), \
                patch.object(gps_print, '_appgate_submit_login', submit), \
                patch.object(gps_print, '_appgate_dashboard_ready', ready):
            gps_print.gerar_print_appgate()
            report['result'] = 'capture_succeeded'
    except Exception as error:
        report['result'] = 'capture_failed'
        report['exception_type'] = type(error).__name__
    finally:
        report['finished_at_utc'] = datetime.now(timezone.utc).isoformat()
        destination.write_text(json.dumps(report, indent=2, ensure_ascii=True), encoding='utf-8')
        print(json.dumps(report, indent=2, ensure_ascii=True))
        print('Diagnostico salvo em: ' + str(destination))
    return 0 if report['result'] == 'capture_succeeded' else 1


if __name__ == '__main__':
    raise SystemExit(main())
