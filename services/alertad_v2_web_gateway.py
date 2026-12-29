"""Only four bound RPCs under sentinel_api; no collector fallback or selection.

The actual web login/DPAPI and production routing are configured separately.
Native rehearsal may SET ROLE on an admin connection to prove effective ACLs;
that does not validate a dedicated API login or credential isolation.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import re
from uuid import uuid4

from services.alertad_v2_capture_sql import CaptureSQLError
from services.alertad_v2_bridge import monitor_body, notification_items
from services.alertad_v2.src.alertad_v2.runtime import health_view
from services.alertad_v2.src.alertad_v2.web_projection import refresh_projection

DATABASE = re.compile(r'sentinel_alertad_v2_web_[0-9]{8}_[0-9]{6}_[0-9]{3}')
RPC = {
    'snapshot': 'SELECT operacional.alertad_v2_web_snapshot()',
    'details': 'SELECT operacional.alertad_v2_web_details(%s,%s,%s)',
    'status': 'SELECT operacional.alertad_v2_web_status(%s)',
    'request': 'SELECT operacional.alertad_v2_web_request(%s)',
}
MESSAGES = {
    'runtime': 'AD: worker encerrado ou indisponível.',
    'directory': 'AD: executor de consultas indisponível.',
    'worker': 'AD: worker indisponível ou com escopo incompleto.',
}


def authorized(value):
    if value is not True:
        raise PermissionError('operator authorization required')


def identifier(value):
    if not isinstance(value, str) or re.fullmatch('[a-f0-9]{32}', value) is None:
        raise ValueError('invalid manual identity')
    return value


def call(cursor, operation, params=()):
    cursor.execute(RPC[operation], params)
    row = cursor.fetchone()
    if row is None or not isinstance(row[0], dict):
        raise CaptureSQLError('resposta_divergente')
    return row[0]


def panel(wire, *, now):
    text = wire['projection_text']
    if not isinstance(text, str) or len(text.encode('utf-8')) > 16*1024**2:
        raise CaptureSQLError('resposta_divergente')
    body = json.loads(text)
    documents = wire['health_documents']
    parsed = {}
    for component in ('runtime', 'directory', 'publication'):
        raw = documents.get(component)
        if raw is not None:
            if not isinstance(raw, str) or len(raw.encode('utf-8')) > 65536:
                raise CaptureSQLError('resposta_divergente')
            parsed[component] = health_view(json.loads(raw), now=now)
    health = parsed.get('runtime', {'status':'unavailable','stale':True})
    for component in ('directory', 'publication'):
        health[component] = parsed.get(component, {'status':'starting','stale':True})
    if [account['account_sid'] for account in body['accounts']] != wire['accounts']:
        raise CaptureSQLError('escopo_divergente')
    return refresh_projection(body, health=health, now=now)


def command(wire):
    result = dict(wire['result'])
    if result.get('status') == 'unavailable':
        reason = result.pop('reason', None)
        if reason not in MESSAGES:
            raise CaptureSQLError('resposta_divergente')
        result['message'] = MESSAGES[reason]
    return result


class WebGateway:
    def __init__(self, database, factory):
        if not isinstance(database, str) or DATABASE.fullmatch(database) is None:
            raise CaptureSQLError('destino_divergente')
        self.database, self.factory = database, factory

    @contextmanager
    def cursor(self, *, write=False):
        completed = False
        try:
            with self.factory() as connection:
                with connection.cursor() as cursor:
                    cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED' if write else
                                   'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                    cursor.execute("SET LOCAL statement_timeout='5s'")
                    cursor.execute("SET LOCAL lock_timeout='100ms'")
                    cursor.execute('SELECT current_database(),current_user,inet_server_port()')
                    if cursor.fetchone() != (self.database,'sentinel_api',5433):
                        raise CaptureSQLError('identidade_api_divergente')
                    yield cursor
                completed = True
        except (CaptureSQLError, ValueError, LookupError, PermissionError):
            raise
        except Exception as error:
            state = getattr(error,'sqlstate',None)
            if write and completed:
                raise CaptureSQLError('commit_incerto',sqlstate=state) from None
            if state=='P0002':
                raise LookupError('manual request not found') from None
            if state=='22023':
                raise ValueError('invalid manual request') from None
            if state=='42501':
                raise PermissionError('API permission denied') from None
            if state=='54000':
                raise RuntimeError('manual queue full') from None
            code='ocupado' if state in {'55P03','40P01','40001','57014'} else 'conflito' if state=='P0001' else 'indisponivel'
            raise CaptureSQLError(code,sqlstate=state) from None

    def monitor(self, *, allowed, now=None, sid=None, offset=0, limit=20, notifications=False):
        authorized(allowed)
        if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=100 or (sid is not None and offset>10000):
            raise ValueError('invalid page')
        now = now or datetime.now(timezone.utc)
        with self.cursor() as cursor:
            body = panel(call(cursor,'snapshot'),now=now)
            if notifications:
                return notification_items(body,limit=limit)
            return monitor_body(body,sid=sid,offset=offset,limit=limit,
                details=lambda account:call(cursor,'details',(account,offset,limit)))

    def request(self, *, allowed, request_id=None):
        authorized(allowed)
        return command(self._request(request_id))

    def _request(self, request_id=None):
        request_id=identifier(request_id or uuid4().hex)
        try:
            with self.cursor(write=True) as cursor:
                return call(cursor,'request',(request_id,))
        except CaptureSQLError as error:
            if error.code=='commit_incerto':
                error.request_id=request_id  # For status reconciliation, never in the error message.
            raise

    def notifications(self, *, allowed, now=None, limit=100):
        if allowed is not True:
            return []
        return self.monitor(allowed=True,now=now,limit=limit,notifications=True)

    def status(self, request_id, *, allowed):
        authorized(allowed)
        request_id=identifier(request_id)
        with self.cursor() as cursor:
            return command(call(cursor,'status',(request_id,)))

    def refresh(self, *, allowed, request_id=None):
        authorized(allowed)
        if request_id is not None:
            return dict(self.status(request_id,allowed=True),poll_timeout_seconds=900)
        wire=self._request()
        result=command(wire)
        if wire['result'].get('reason') in {'runtime','directory'}:
            return result
        return dict(result,poll_timeout_seconds=900)
