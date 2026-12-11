"""Interface local com worker e SQLite reais, eventos sintéticos e nenhum AD/Graph.

Executar da raiz: python scripts/preview_admin_monitor.py --port 5088
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import sys
import tempfile
from threading import Lock
from types import SimpleNamespace
from xml.etree.ElementTree import Element, SubElement, tostring

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from flask import Flask, jsonify, redirect, render_template, request, url_for
from werkzeug.routing import BuildError

from services.alertad_monitoring import monitor_data, manual_refresh_data
from services.fortinet_monitoring import classify_snapshot
from services.alertad_notifications import load_alertad_notifications
from services.alertad_v1.src.alertad.contracts import CollectedEvent, DirectoryLockoutState, DirectoryPasswordExpiry, EventBatch, EventCheckpoint
from services.alertad_v1.src.alertad.password_expiry import PasswordExpiryMonitor
from services.alertad_v1.src.alertad.directory import DirectoryTemporaryError
from services.alertad_v1.src.alertad.lockouts import LockoutMonitor
from services.alertad_v1.src.alertad.persistence import EventStore
from services.alertad_v1.src.alertad.parsing import parse_windows_event
from services.alertad_v1.src.alertad.rules import GroupMatcher
from services.alertad_v1.src.alertad.worker import AlertWorker
from scripts.alertad_capture import load_capture, import_records, date as capture_date


class SyntheticSource:
    source = 'local-simulation'

    def __init__(self):
        self.events = []

    def read_new_events(self, checkpoint, *, limit):
        start = checkpoint.sequence if checkpoint else 0
        batch = tuple(CollectedEvent(text, EventCheckpoint(self.source, str(index+1), 'simulation', index+1))
                      for index, text in enumerate(self.events[start:start+limit], start))
        return EventBatch(batch, batch[-1].checkpoint if batch else checkpoint,
                          start+len(batch) < len(self.events))


class SyntheticDirectory:
    def __init__(self, scenario):
        self.scenario = scenario

    def read_password_expiry(self, sid):
        result=self.scenario.password_data[sid]
        if isinstance(result,Exception):
            raise result
        return result

    def read_lockout(self, sid):
        # Cenário padrão: o AD simulado já expirou o bloqueio após uma hora.
        at = self.scenario.locks.get(sid)
        mode = self.scenario.directory_modes.get(sid, 'automatic')
        if mode == 'unavailable':
            raise DirectoryTemporaryError('synthetic_directory_unavailable')
        locked = mode == 'locked' or (mode == 'automatic' and bool(at and self.scenario.now < at+timedelta(hours=1)))
        return DirectoryLockoutState(locked, at, 'DC-SIMULADO.example.test')


class Scenario:
    def __init__(self, path, *, password_expiry=False, capture=None):
        self.now = datetime.now(timezone.utc)
        self.guard = Lock()
        self.locks = {}
        self.directory_modes = {}
        self.password_enabled = password_expiry
        self.password_data = {}
        self.seen_notifications = set()
        self.cleared_notifications = set()
        self.source = SyntheticSource()
        self.store = EventStore(path/'simulation.db', database_mode='dry_run')
        self.config = {'alertad': {'enabled': True, 'sqlite_path': str(self.store.database_path)}}
        self.capture = capture
        if capture is not None:
            self._load_capture(path,capture)
            return
        names = ('adm.infra', 'svc.integracao', 'generica.operacao', 'adm.backup', 'svc.relatorios', 'adm.contingencia', 'svc.critica', 'svc.nova')
        self.accounts = [{'SID': f'S-1-5-21-1000000000-2000000000-3000000000-{1101+i}',
                          'SamAccountName': name, 'UserPrincipalName': name+'@example.test', 'Enabled': True}
                         for i, name in enumerate(names)]
        scope = path/'scope.json'
        scope.write_text(json.dumps({'assinatura':'AlertAD-Autenticacoes', 'dominioDns':'example.test',
                                    'dominioNetbios':'EXAMPLE', 'contas':self.accounts}), encoding='utf-8')
        directory = SyntheticDirectory(self)
        for account, days in zip(self.accounts, (14, 7, 3, 2, 1, 0, -4, None)):
            self.password_data[account['SID']] = DirectoryPasswordExpiry(
                self.now + timedelta(days=days) if days is not None else None,
                self.now - timedelta(days=90), never_expires=days is None)
        monitor = LockoutMonitor(self.store, directory, scope)
        self.worker = AlertWorker(source=self.source, store=self.store, resolver=None,
            matcher=GroupMatcher(), channels=(), dry_run=True, lockouts=monitor, clock=lambda:self.now,
            password_expiry=PasswordExpiryMonitor(self.store, directory) if password_expiry else None)
        self.worker.ingest_available()
        for index, count in ((0,3),(1,2),(2,1),(6,3)):
            for _ in range(count):
                self.emit(self.accounts[index]['SID'], 4771)
        for index in (0,1,3):
            self.emit(self.accounts[index]['SID'], 4624)
        self.emit(self.accounts[0]['SID'], 4740)
        self.emit(self.accounts[0]['SID'], 4625)
        if password_expiry:
            self.worker.run_maintenance()

    def _load_capture(self,path,capture):
        self.now=capture_date(capture['captured_at_utc'])
        self.password_enabled=True
        self.accounts=[dict(SID=a['sid'],SamAccountName=a['name'],
                            UserPrincipalName=a['name']+'@example.test',Enabled=a['enabled'])
                       for a in capture['accounts']]
        scope=path/'scope.json'
        scope.write_text(json.dumps(dict(assinatura='AlertAD-Autenticacoes',dominioDns='example.test',
                                         dominioNetbios='EXAMPLE',contas=self.accounts)),encoding='utf-8')
        for account in capture['accounts']:
            if account['status']!='ok':
                result=DirectoryTemporaryError('capture_directory_unavailable')
            else:
                result=DirectoryPasswordExpiry(
                    capture_date(account['expires_at_utc']) if account.get('expires_at_utc') else None,
                    capture_date(account['password_last_set_utc']) if account.get('password_last_set_utc') else None,
                    account['never_expires'],account['must_change'])
            self.password_data[account['sid']]=result
        directory=SyntheticDirectory(self)
        monitor=LockoutMonitor(self.store,directory,scope)
        self.worker=AlertWorker(source=self.source,store=self.store,resolver=None,matcher=GroupMatcher(),
            channels=(),dry_run=True,lockouts=monitor,clock=lambda:self.now,
            password_expiry=PasswordExpiryMonitor(self.store,directory))
        import_records(self.store,capture)
        # Carrega somente a validade capturada; não reconcilia bloqueios ou coleta eventos.
        self.worker.password_expiry.run(monitor.accounts,self.now,())

    def emit(self, sid, event_id):
        account = next(item for item in self.accounts if item['SID']==sid)
        self.now += timedelta(seconds=1)
        event = Element('Event'); system = SubElement(event, 'System')
        SubElement(system, 'Provider', Name='Microsoft-Windows-Security-Auditing')
        for key, value in {'EventID':event_id, 'EventRecordID':len(self.source.events)+1,
                           'Channel':'Security', 'Computer':'DC-SIMULADO.example.test'}.items():
            SubElement(system,key).text=str(value)
        SubElement(system,'TimeCreated',SystemTime=self.now.isoformat())
        data = SubElement(event,'EventData')
        fields = {'TargetUserName':account['SamAccountName'], 'TargetDomainName':'EXAMPLE',
                  'TargetSid':sid, 'Status':'0x0' if event_id==4624 else '0x18',
                  'IpAddress':'10.20.8.12', 'WorkstationName':'APP-SIMULADO', 'LogonType':'3'}
        for key, value in fields.items():
            SubElement(data,'Data',Name=key).text=value
        if event_id==4740:
            self.locks[sid]=self.now
        elif event_id==4767:
            self.locks.pop(sid, None)
            self.directory_modes.pop(sid, None)
        self.source.events.append(tostring(event, encoding='unicode'))
        self.worker.ingest_available()


def create_demo_app(path, *, password_expiry=False, capture=None):
    app = Flask(__name__, template_folder=str(ROOT/'templates'), static_folder=str(ROOT/'static'))
    app.secret_key = 'local-synthetic-demo-only'
    scenario = Scenario(path, password_expiry=password_expiry,capture=capture)
    app.config['SCENARIO'] = scenario

    def demo_url(endpoint, **values):
        try:
            return url_for(endpoint, **values)
        except BuildError:
            return '#'

    app.jinja_env.globals['url_for'] = demo_url

    @app.before_request
    def local_only():
        if request.host.split(':')[0] not in {'127.0.0.1','localhost'}:
            return jsonify(error='Simulação disponível somente em localhost'), 403
        if request.method=='POST' and request.headers.get('Origin') not in {None,request.host_url.rstrip('/')}:
            return jsonify(error='Origem inválida'), 403

    @app.context_processor
    def shell():
        return {'current_user':SimpleNamespace(is_authenticated=True, id='simulacao.local',
                    display_name='Homologação local', get_id=lambda:'simulacao.local'),
                'sentinel_access':{'operator':True,'corporate':True,'full_view':True,'allowed':set()},
                'sofia_enabled':True, 'csrf_token':lambda:'local-simulation'}

    @app.get('/')
    def index():
        return redirect('/admin-logins?area=ad')

    @app.get('/admin-logins')
    def listar_admin_logins():
        devices = {
            'FGT-SIMULADO': {'nome':'FGT-SIMULADO','tipo':'fortigate','admins':['admin','adm.rede','admin.temp'],
                'novos':['admin.temp'],'removidos':[],'offline':True,'sem_permissao':False,
                'consulta_indisponivel':False,'monitoramento_limitado':False},
            'FMG-SIMULADO': {'nome':'FMG-SIMULADO','tipo':'fortimanager','admins':['admin','adm.rede'],
                'novos':[],'removidos':[],'offline':False,'sem_permissao':False,
                'consulta_indisponivel':False,'monitoramento_limitado':False},
        }
        for suffix, flags in {
            'OFFLINE': {'offline': True, 'consulta_indisponivel': True},
            'INDISPONIVEL': {'consulta_indisponivel': True},
            'LIMITADO': {'monitoramento_limitado': True},
            'SEM-BASE': {},
        }.items():
            key = 'FGT-' + suffix
            devices[key] = dict(nome=key, tipo='fortigate', admins=['admin'], novos=[],
                removidos=[], offline=False, sem_permissao=False,
                consulta_indisponivel=False, monitoramento_limitado=False)
            devices[key].update(flags)
        return render_template('admin_logins.html', **classify_snapshot({'dispositivos': devices}),
            baseline={key: (['admin','adm.rede'] if key in {'FGT-SIMULADO','FMG-SIMULADO'} else ['admin'])
                      for key in devices if key != 'FGT-SEM-BASE'},
            admin_eventos=[{'timestamp':'Hoje','device_name':'FGT-SIMULADO','acao':'add',
                           'objeto':'admin.temp','usuario_op':'adm.rede','interface':'Simulação local'}],
            cache_atualizado_em=scenario.now.isoformat(), admin_monitor_demo=True,
            admin_monitor_password_demo=scenario.password_enabled,
            admin_monitor_capture=scenario.capture)

    @app.get('/api/admin-monitor/ad')
    @app.get('/api/admin-monitor/ad/<sid>')
    def api_admin_monitor_ad(sid=None):
        try:
            with scenario.guard:
                data=monitor_data(scenario.config, authorized=True, environ={}, sid=sid,
                    offset=int(request.args.get('offset',0)), limit=int(request.args.get('limit',20)), now=scenario.now)
                if scenario.capture is not None:
                    unavailable=scenario.capture.get('metadata',{}).get('unavailable_sections',[])
                    data['authentications_available']='authentications' not in unavailable
                    data['lockouts_available']='lockouts' not in unavailable
                    data['alerts_available']='alerts' not in unavailable
                    for account in data.get('accounts',[]):
                        account['access_data_available']=data['authentications_available']
                return jsonify(data)
        except (ValueError,LookupError):
            return jsonify(error='Consulta inválida'),400

    @app.post('/api/admin-monitor/ad-refresh')
    @app.get('/api/admin-monitor/ad-refresh/<request_id>')
    def api_admin_monitor_refresh(request_id=None):
        if scenario.capture is not None:
            return jsonify(status='offline')
        if not scenario.password_enabled:
            return jsonify(status='disabled')
        with scenario.guard:
            data = manual_refresh_data(scenario.config, authorized=True, environ={},
                                       request_id=request_id, now=scenario.now)
            if request_id is None:
                # Mesmo pedido e monitor usados em produção; diretório é sintético.
                scenario.worker.password_expiry.run(scenario.worker.lockouts.accounts,
                                                    scenario.now, ())
                data = manual_refresh_data(scenario.config, authorized=True, environ={},
                                           request_id=data['id'], now=scenario.now)
            return jsonify(data)

    @app.post('/simulation')
    def simulate():
        if scenario.capture is not None:
            return jsonify(error='Captura offline: simulações desativadas.'),403
        data=request.get_json(silent=True) or {}
        if data.get('sid') not in {item['SID'] for item in scenario.accounts}:
            return jsonify(error='Conta de simulação inválida'),400
        with scenario.guard:
            if data.get('action')=='failure':
                scenario.emit(data['sid'],4771)
            elif data.get('action')=='success':
                scenario.emit(data['sid'],4624)
            elif data.get('action')=='protocols':
                for event_id in (4625,4771,4776):
                    scenario.emit(data['sid'],event_id)
            elif data.get('action')=='duplicate':
                xml = next((text for text in reversed(scenario.source.events)
                            if getattr(parse_windows_event(text, include_lockouts=True,
                                include_authentication=True), 'account_sid', None) == data['sid']), None)
                if xml is None:
                    return jsonify(error='Esta conta ainda não tem evento para repetir.'),400
                scenario.source.events.append(xml)
                scenario.worker.ingest_available()
            elif data.get('action')=='lock':
                scenario.emit(data['sid'],4740)
            elif data.get('action')=='unlock':
                scenario.emit(data['sid'],4767)
            elif data.get('action') in {'hold','unavailable','release'}:
                scenario.directory_modes[data['sid']] = {
                    'hold':'locked', 'unavailable':'unavailable', 'release':'unlocked',
                }[data['action']]
            elif data.get('action')=='advance':
                scenario.now+=timedelta(minutes=65)
                scenario.worker.run_maintenance()
            elif data.get('action')=='advance5':
                scenario.now+=timedelta(minutes=5)
                scenario.worker.run_maintenance()
            elif data.get('action')=='advance_day' and scenario.password_enabled:
                scenario.now+=timedelta(days=1)
                scenario.worker.run_maintenance()
            elif data.get('action')=='password_reset' and scenario.password_enabled:
                scenario.password_data[data['sid']] = DirectoryPasswordExpiry(
                    scenario.now + timedelta(days=90), scenario.now)
            else:
                return jsonify(error='Ação de simulação inválida'),400
        return jsonify(success=True)

    @app.get('/api/notifications')
    def api_notifications():
        with scenario.guard:
            notifications=load_alertad_notifications(scenario.config,authorized=True,environ={},now=scenario.now)
            notifications = [item for item in notifications if item.get('persistent') or item['id'] not in scenario.cleared_notifications]
            for item in notifications:
                item['read'] = not item.get('persistent') and item['id'] in scenario.seen_notifications
        return jsonify(success=True,notifications=notifications,
            unread_count=sum(not item['read'] for item in notifications),updated_at=scenario.now.isoformat())

    @app.post('/api/notifications/seen')
    def api_notifications_seen():
        with scenario.guard:
            scenario.seen_notifications.update((request.get_json(silent=True) or {}).get('ids', []))
        return jsonify(success=True)

    @app.post('/api/notifications/clear')
    def api_notifications_clear():
        with scenario.guard:
            scenario.cleared_notifications.update((request.get_json(silent=True) or {}).get('ids', []))
        return jsonify(success=True)

    @app.post('/sofia/chat', endpoint='sofia.chat')
    def sofia_chat():
        return jsonify(error='A simulação local não consulta a assistente corporativa.'),503

    @app.post('/sofia/cancel', endpoint='sofia.cancel_chat')
    def sofia_cancel():
        return jsonify(success=True)

    return app


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port',type=int,default=5088)
    parser.add_argument('--password-expiry',action='store_true')
    parser.add_argument('--capture',type=Path,help='JSON anonimizado coletado no Rigel; sem consultas externas')
    args=parser.parse_args()
    capture=load_capture(args.capture) if args.capture else None
    with tempfile.TemporaryDirectory(prefix='sentinel-admin-demo-') as directory:
        create_demo_app(Path(directory),password_expiry=args.password_expiry,capture=capture).run(host='127.0.0.1',port=args.port,debug=False,threaded=True)
