"""Enroll the AppGate password typed in Edge, only after a successful login."""

import argparse
import logging
from pathlib import Path
import sys
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
REFERENCE = 'environment/appgate/password'


class EnrollmentError(RuntimeError):
    pass


def field_diagnostic(driver):
    try:
        data = driver.execute_script('''
            const result = {};
            for (const id of ['username', 'secretkey']) {
                const element = document.getElementById(id);
                result[id] = {
                    present: Boolean(element),
                    visible: Boolean(element && element.getClientRects().length),
                    disabled: Boolean(element && element.disabled),
                    type: element ? element.type : null
                };
            }
            return result;
        ''')
        if not isinstance(data, dict):
            return 'Estado dos campos indisponivel.'
        parts = []
        for name in ('username', 'secretkey'):
            state = data.get(name) or {}
            if not isinstance(state, dict):
                continue
            kind = state.get('type')
            kind = kind if kind in {'text', 'password', 'hidden'} else 'outro'
            parts.append(
                f'{name}: presente={state.get("present") is True}, '
                f'visivel={state.get("visible") is True}, '
                f'desabilitado={state.get("disabled") is True}, tipo={kind}'
            )
        return '; '.join(parts)
    except Exception:
        return 'Estado dos campos indisponivel.'


def enroll(driver, store, url, username, fields, wait_login, pause=input):
    previous = store.get(REFERENCE)
    driver.get(url)
    fields(driver, wait=True)
    print('No Edge, preencha usuario e senha. NAO clique em Login nem pressione Enter no navegador.', flush=True)
    pause('Volte a este terminal e pressione Enter quando os campos estiverem preenchidos: ')
    expected = urlsplit(url)
    current = urlsplit(driver.current_url)
    if (expected.scheme, expected.hostname, expected.port) != (current.scheme, current.hostname, current.port):
        raise EnrollmentError('Pagina mudou de origem. DPAPI nao alterado.')
    current_fields = fields(driver, wait=False)
    if not current_fields:
        raise EnrollmentError('Formulario nao disponivel. DPAPI nao alterado. ' + field_diagnostic(driver))
    _, user_field, password_field = current_fields
    if user_field.get_property('value') != username:
        raise EnrollmentError('Usuario do navegador diferente do AppGate configurado. DPAPI nao alterado.')
    candidate = password_field.get_property('value')
    if not isinstance(candidate, str) or not candidate:
        raise EnrollmentError('Campo de senha vazio. DPAPI nao alterado.')
    print('Senha no navegador igual a anterior do DPAPI: ' + str(candidate == previous), flush=True)
    submitted = driver.execute_script('''
        if (typeof try_login !== 'function' || typeof elm_username === 'undefined' ||
            typeof elm_secretkey === 'undefined' || elm_username !== arguments[0] ||
            elm_secretkey !== arguments[1] || elm_username.value !== arguments[2] ||
            elm_secretkey.value !== arguments[3]) return false;
        if (typeof buf_request_in_progress !== 'undefined' && buf_request_in_progress) return false;
        try_login();
        return true;
    ''', user_field, password_field, username, candidate)
    if submitted is not True:
        raise EnrollmentError('Formulario nao pronto. Login nao reenviado; DPAPI nao alterado.')
    wait_login(driver)
    # No vault writes before the authenticated dashboard has been verified.
    try:
        store.put(REFERENCE, candidate)
        if store.get(REFERENCE) != candidate:
            raise EnrollmentError('Falha na conferencia do DPAPI. Confira antes de prosseguir.')
    except EnrollmentError:
        raise
    except Exception:
        raise EnrollmentError('Falha ao gravar ou conferir o DPAPI. Confira antes de prosseguir.') from None
    print('Login confirmado no dashboard. Senha do AppGate gravada e conferida no DPAPI.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='Allow updating only the AppGate password after login.')
    args = parser.parse_args()
    if not args.apply:
        parser.error('Use --apply para autorizar a atualizacao da senha do AppGate.')
    if not sys.stdin.isatty():
        parser.error('Execute em terminal interativo.')
    sys.path.insert(0, str(ROOT))
    import gps_print
    from core.secret_store import JsonSecretStore
    from selenium import webdriver
    from selenium.webdriver.support.ui import WebDriverWait

    for name in ('selenium.webdriver.remote.remote_connection', 'urllib3.connectionpool'):
        logging.getLogger(name).setLevel(logging.WARNING)
    config = gps_print.APPGATE_CONFIG
    url = config.get('url') or ''
    username = config.get('username') or ''
    if not url or username != 'observador':
        print('Confira appgate.url e appgate.username=observador. Nada alterado.')
        return 1
    driver = None
    try:
        store = JsonSecretStore()
        store.get(REFERENCE)
        opts = webdriver.EdgeOptions()
        opts.add_argument('--ignore-certificate-errors')
        opts.add_argument('--window-size=1600,1200')
        opts.set_capability('acceptInsecureCerts', True)
        driver = webdriver.Edge(options=opts)
        def fields(browser, *, wait):
            if wait:
                return WebDriverWait(browser, 30).until(gps_print._appgate_login_fields)
            return gps_print._appgate_login_fields(browser)
        def wait_login(browser):
            WebDriverWait(browser, 45).until(gps_print._appgate_dashboard_ready)
        enroll(driver, store, url, username, fields, wait_login)
        return 0
    except EnrollmentError as error:
        print(str(error))
        return 1
    except Exception as error:
        print('Etapa interrompida. Tipo: ' + type(error).__name__ + '. Nao repita sem conferir o resultado.')
        return 1
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass


if __name__ == '__main__':
    raise SystemExit(main())
