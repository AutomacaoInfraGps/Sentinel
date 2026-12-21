"""Despacho opcional: backend -> HTTP autenticado -> PAD -> executor local reservado."""
import json
import logging
import os
from pathlib import Path
import time
from urllib.parse import urlencode, urlsplit, parse_qsl
from urllib.request import Request
from uuid import UUID
from core.secret_store import JsonSecretStore
from .errors import MESSAGES
from .persistence import JobStore
from .runner import cancellation_path
from .session_gate import SessionGate, desktop_lease
from .windows_sessions import WindowsSessions, SessionError
from .watchdog import start_watchdog, stop_result

LOG = logging.getLogger(__name__)
SIGNED_URL_REFERENCE = 'access-review/automate/signed-url'


def validate_endpoint(url, *, signed=False):
    """Restringe destinos e nunca inclui a credencial no erro de validação."""
    try:
        if not isinstance(url, str) or not 1 <= len(url) <= 16384 or any(ord(c) < 33 or ord(c) > 126 for c in url):
            raise ValueError()
        parsed = urlsplit(url)
        if (parsed.scheme != 'https' or parsed.username or parsed.password or parsed.fragment
                or not parsed.hostname or parsed.port not in (None, 443)
                or not (parsed.hostname.endswith('.logic.azure.com')
                        or parsed.hostname.endswith('.environment.api.powerplatform.com'))):
            raise ValueError()
        parameters = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True)
        signatures = [(key, value) for key, value in parameters if key.casefold() == 'sig']
        if signed:
            if (len(signatures) != 1 or signatures[0][0] != 'sig' or not signatures[0][1]
                    or not parsed.path.endswith('/triggers/manual/paths/invoke')):
                raise ValueError()
        elif signatures:
            raise ValueError()
        return url
    except (ValueError, TypeError):
        raise SessionError('AUTOMATE_CONFIG') from None


def signed_endpoint(store=None):
    try:
        url = (store or JsonSecretStore()).get_many([SIGNED_URL_REFERENCE])[SIGNED_URL_REFERENCE]
    except Exception:
        raise SessionError('AUTOMATE_URL_UNAVAILABLE') from None
    return validate_endpoint(url, signed=True)


def enabled():
    return os.environ.get('SENTINEL_AD_EXECUTOR', 'local') == 'power_automate'


def configuration():
    """A URL assinada nunca integra o retorno da configuração nem variáveis de ambiente."""
    try:
        account = os.environ['SENTINEL_AUTOMATE_WINDOWS_ACCOUNT']
        from .service_account import ACCOUNT_PATTERN
        if not ACCOUNT_PATTERN.fullmatch(account):
            raise ValueError()
        auth = os.environ.get('SENTINEL_AUTOMATE_AUTH', 'oauth')
        if auth == 'sas':
            signed_endpoint()  # Falha de cofre/configuração antes da reserva remota.
            return None, None, None, account
        if auth != 'oauth':
            raise ValueError()
        tenant = str(UUID(os.environ['SENTINEL_AUTOMATE_TENANT_ID']))
        client = str(UUID(os.environ['SENTINEL_AUTOMATE_CLIENT_ID']))
        url = validate_endpoint(os.environ['SENTINEL_AUTOMATE_URL'])
        return tenant, client, url, account
    except (KeyError, ValueError):
        raise SessionError('AUTOMATE_CONFIG') from None


def _post(url, body, headers):
    # Nunca permitir redirects com token ou segredo no corpo.
    from urllib.request import build_opener, HTTPRedirectHandler
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    request = Request(url, data=body, headers=headers, method='POST')
    with build_opener(NoRedirect()).open(request, timeout=30) as response:
        data = response.read(65537)
        if len(data) > 65536:
            raise ValueError('Resposta excede limite.')
        return response.status, data


def trigger(job_id, config):
    tenant, client, url, _ = config
    try:
        headers = {'Content-Type': 'application/json'}
        if tenant is None:
            url = signed_endpoint()
        else:
            secret = JsonSecretStore().get_many(['access-review/automate/client-secret'])['access-review/automate/client-secret']
            body = urlencode({'client_id': client, 'client_secret': secret, 'grant_type': 'client_credentials',
                              'scope': 'https://service.flow.microsoft.com/.default'}).encode()
            _, data = _post(f'https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token', body,
                            {'Content-Type': 'application/x-www-form-urlencoded'})
            headers['Authorization'] = 'Bearer ' + json.loads(data)['access_token']
        status, _ = _post(url, json.dumps({'execution_id': str(UUID(job_id))}).encode(),
                          headers)
        if status not in (200, 202):
            raise ValueError()
    except Exception as exc:
        # Nunca registrar corpo HTTP, URL completa, token ou representação da exceção.
        LOG.error('code=AUTOMATE_DISPATCH_FAILED execution=%s exception_type=%s http_status=%s',
                  job_id, type(exc).__name__, getattr(exc, 'code', None) if isinstance(getattr(exc, 'code', None), int) else None)
        raise SessionError('AUTOMATE_DISPATCH_FAILED') from None


def probe_signed_endpoint():
    """Teste explícito contra o fluxo de resposta TESTE_HTTP_OK; não acessa WTS ou AD."""
    from uuid import uuid4
    try:
        status, body = _post(signed_endpoint(), json.dumps({'execution_id': str(uuid4())}).encode(),
                             {'Content-Type': 'application/json'})
        if status != 200 or json.loads(body).get('status') != 'TESTE_HTTP_OK':
            raise ValueError()
    except Exception as exc:
        LOG.error('code=AUTOMATE_TEST_FAILED exception_type=%s', type(exc).__name__)
        raise SessionError('AUTOMATE_TEST_FAILED') from None


def dispatch(job_id, root, progress, cancelled, *, notify=None, observe=None, request_consent=True):
    store = JobStore(root)
    def emit(state, message, session_stage=None):
        LOG.info('execution=%s status=%s message=%s', job_id, state, message)
        store.append_event(job_id, 'queue', state, message, session_stage=session_stage)

    emit('running', '[AUTOMATE_PREPARING] Conferindo configuração e disponibilidade da sessão gráfica.')
    config = configuration()
    start_watchdog(job_id, root)
    from .attribution import attribution_author
    requester = attribution_author(store.get(job_id)['meta']['attribution'])
    gate = SessionGate(WindowsSessions(), config[3], reuse=True, requester=requester, request_consent=request_consent)
    last_stage = None
    try:
        while True:
            if cancelled():
                raise SessionError(stop_result(root, job_id)['code'])
            try:
                with desktop_lease(root):
                    stage = gate.step()
            except SessionError as exc:
                if exc.code != 'DESKTOP_BUSY':
                    raise
                stage = exc.code
            if stage != last_stage:
                progress(1, f'[{stage}] {MESSAGES[stage]}')
                if notify:
                    notify(stage)
                emit('running', f'[{stage}] {MESSAGES[stage]}', session_stage=stage)
                last_stage = stage
            if stage == 'SESSION_READY':
                break
            time.sleep(2)
    finally:
        gate.close()
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT payload FROM jobs WHERE id=?', (job_id,)).fetchone()
        job = json.loads(row[0])
        if job['status'] != 'running':
            return job.get('result') or stop_result(root, job_id)
        if cancelled():
            raise SessionError(stop_result(root, job_id)['code'])
        job['meta']['_automate'] = {'state': 'dispatched', 'at': time.time()}
        db.execute('UPDATE jobs SET payload=? WHERE id=?', (json.dumps(job), job_id))
    emit('running', '[AUTOMATE_DISPATCHING] Enviando a solicitação ao Power Automate; aguardando o executor.')
    try:
        trigger(job_id, config)
    except SessionError:
        # Timeout HTTP pode significar chamada aceita: não liberar nem repetir às cegas.
        current = store.get(job_id)
        current['message'] = '[AUTOMATE_DISPATCH_FAILED] Aguardando confirmação do acionamento; não será repetido automaticamente.'
        store.save(current)
        emit('warning', current['message'])
    last_state = 'dispatched'
    last_notice = time.monotonic()
    while True:
        job = store.refresh(job_id)
        if observe:
            observe(job)
        meta = job.get('meta') or {}
        state = meta.get('_automate') or {}
        if state.get('state') != last_state:
            last_state = state.get('state')
            if last_state == 'executing':
                emit('running', '[AUTOMATE_EXECUTING] Executor assumiu a revisão na sessão gráfica.')
        if last_state == 'dispatched' and time.monotonic() - last_notice >= 60:
            last_notice = time.monotonic()
            emit('running', '[AUTOMATE_WAITING_EXECUTOR] Solicitação enviada; o executor ainda não confirmou o início. Confira o histórico cloud se a espera persistir.')
        if job['status'] in ('completed', 'failed'):
            return job.get('result') or {'success': False, 'outcome': 'failed', 'message': job['message']}
        if state.get('state') == 'dispatched' and time.time() - state['at'] > 600:
            # Mantém a reserva e permite cancelamento; não cria outra execução.
            job['message'] = f"[AUTOMATE_TIMEOUT] {MESSAGES['AUTOMATE_TIMEOUT']}"
            store.save(job)
        if cancelled() and state.get('state') == 'dispatched':
            # Reserva e consumo disputam a mesma transação; não encerra um worker já iniciado.
            if store.cancel_pending_automate(job_id):
                return store.get(job_id)['result']
        time.sleep(2)
