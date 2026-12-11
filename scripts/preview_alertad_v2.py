"""Local synthetic integrated preview. Real Windows/AD/Graph adapters are never constructed."""
from datetime import datetime,timedelta,timezone
import json
from pathlib import Path
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'services/alertad_v2/src')]

from flask import jsonify,request
from scripts.preview_admin_monitor import create_demo_app
from services.alertad_monitoring import monitor_data,manual_refresh_data
from services.alertad_notifications import load_alertad_notifications
from alertad_v2.contracts import Envelope
from alertad_v2.integrated import IntegratedEffects
from alertad_v2.journal import SqliteCaptureJournal
from alertad_v2.directory_tasks import IntegratedDirectoryTasks,PasswordFacts,LockoutFacts
from alertad_v2.mailbox import CommandMailbox
from alertad_v2.recovery import RecoveryController
from alertad_v2.runtime import Runtime,write_health
from alertad_v2.simulated import SimulatedLog
from alertad_v2.windows_source import Scope
from alertad_v2.web_projection import build_projection


class IntegratedScenario:
    def __init__(self,path,*,expanded=False):
        self.root=Path(path)
        self.root.mkdir(parents=True,exist_ok=True)
        self.now=datetime(2026,12,3,12,tzinfo=timezone.utc)
        self.accounts={f'S-1-5-21-1-2-3-{index}':name for index,name in ((10,'adm.exemplo'),(11,'svc.exemplo'),(12,'Fortinet'))}
        if expanded:
            self.accounts.update({f'S-1-5-21-1-2-3-{13+index}':f'adm.demo{index+1:02d}' for index in range(12)})
        self.scope=Scope(self.accounts,domains=('example.test',))
        self.effects=IntegratedEffects(self.root/'effects.db',scope=self.scope)
        self.effects.set_access_exceptions(('Fortinet',))
        self.journal=SqliteCaptureJournal(self.root/'capture.db')
        self.directory=IntegratedDirectoryTasks(self.root/'directory.db')
        self.directory.sync_accounts(self.accounts)
        self.mailbox=CommandMailbox(self.root/'web_commands'/'commands.db',create=True)
        self.source=SimulatedLog()
        self.runtime=Runtime(RecoveryController(self.journal,self.source,source_name='synthetic'),self.effects,
                             self.root/'health.json',clock=lambda:self.now)
        self.runtime.start(now=self.now)
        self.number=0
        self.modes={}
        self.passwords={sid:PasswordFacts(self.now+timedelta(days=14 if index==0 else -2 if index==1 else 90),
                                        self.now-timedelta(days=76)) for index,sid in enumerate(self.accounts)}
        if expanded:
            for index,sid in enumerate(tuple(self.accounts)[3:]):
                remaining=(-2,-14,-15,-16,-30)[index] if index<5 else index-4 if index<9 else 60
                self.passwords[sid]=PasswordFacts(self.now+timedelta(days=remaining),self.now-timedelta(days=76))
        self.config={'alertad_v2':{'enabled':True,'state_dir':str(self.root)}}
        for index,sid in enumerate(self.accounts):
            for _ in range(3 if index<3 else index%4):
                self.emit(sid,4771)
            if expanded and index>=3:
                self.emit(sid,4624)
                if index<8:
                    self.modes[sid]='locked'
                    self.emit(sid,4740)
        self.step()

    def read_password(self,sid):
        return self.passwords[sid]

    def read_lockout(self,sid):
        return LockoutFacts(self.modes.get(sid)=='locked')

    def emit(self,sid,code):
        # Separate user actions must not share an occurrence timestamp. At an
        # actual tie the detector deliberately gives explicit unlock priority.
        self.now+=timedelta(microseconds=1)
        self.number+=1
        body={'kind':'lockout' if code in {4740,4767} else 'authentication','account_id':sid,
              'account_name':self.accounts[sid],'event_id':code,'outcome':'success' if code==4624 else 'failure',
              'workstation':'estacao.example.test'}
        self.source.extend([Envelope('synthetic-'+str(self.number),self.now,json.dumps(body))])

    def step(self):
        self.runtime.step(now=self.now)
        for row in self.effects._connection.execute('SELECT account_id,lock_key,lock_at,locked FROM accounts WHERE lock_key IS NOT NULL').fetchall():
            self.directory.record_lockout(row[0],row[1],at=datetime.fromisoformat(row[2]),locked=bool(row[3]))
        self.mailbox.touch(self.accounts,now=self.now)
        self.directory.plan_day(now=self.now)
        self.mailbox.consume(self.directory,now=self.now)
        self.directory.run_due(self,now=self.now,limit=20)
        self.mailbox.consume(self.directory,now=self.now)
        self.directory.plan_notices(now=self.now)
        (self.root/'published').mkdir(exist_ok=True)
        write_health(self.root/'published'/'monitor.json',build_projection(self.root,self.scope,now=self.now))

    def close(self):
        self.mailbox.close()
        self.directory.close()
        self.effects.close()
        self.journal.close()


def create_v2_demo_app(path,*,expanded=False):
    app=create_demo_app(Path(path)/'shell',password_expiry=True)
    scenario=IntegratedScenario(Path(path)/'v2',expanded=expanded)
    app.config['V2_SCENARIO']=scenario

    def api_ad(sid=None):
        try:
            return jsonify(monitor_data(scenario.config,authorized=True,environ={},now=scenario.now,sid=sid,
                                        offset=int(request.args.get('offset',0)),limit=int(request.args.get('limit',20))))
        except (ValueError,LookupError):
            return jsonify(error='Consulta inválida'),400

    def api_refresh(request_id=None):
        result=manual_refresh_data(scenario.config,authorized=True,environ={},now=scenario.now,request_id=request_id)
        if request_id is None and result.get('id'):
            scenario.step()
            result=manual_refresh_data(scenario.config,authorized=True,environ={},now=scenario.now,request_id=result['id'])
        return jsonify(result)

    def notifications():
        rows=load_alertad_notifications(scenario.config,authorized=True,environ={},now=scenario.now)
        return jsonify(success=True,notifications=[dict(row,read=False) for row in rows],unread_count=len(rows))

    def simulate():
        body=request.get_json(silent=True) or {}
        sid=body.get('sid')
        if sid not in scenario.accounts:
            return jsonify(error='Conta de simulação inválida'),400
        action=body.get('action')
        codes={'failure':4771,'success':4624,'lock':4740,'unlock':4767}
        if action in codes:
            scenario.emit(sid,codes[action])
        elif action=='duplicate':
            scenario.source.extend([scenario.source.events[-1]])
        elif action=='protocols':
            for code in (4625,4771,4776):
                scenario.emit(sid,code)
        elif action in {'advance','advance5','advance_day'}:
            scenario.now+=timedelta(minutes=65 if action=='advance' else 5 if action=='advance5' else 1440)
        elif action=='password_reset':
            scenario.passwords[sid]=PasswordFacts(scenario.now+timedelta(days=90),scenario.now)
        elif action in {'hold','release'}:
            scenario.modes[sid]='locked' if action=='hold' else 'unlocked'
        else:
            return jsonify(error='Ação inválida'),400
        scenario.step()
        return jsonify(success=True)

    app.view_functions.update(api_admin_monitor_ad=api_ad,api_admin_monitor_refresh=api_refresh,
                              api_notifications=notifications,simulate=simulate)
    return app


if __name__=='__main__':
    with tempfile.TemporaryDirectory(prefix='alertad-v2-demo-') as folder:
        app=create_v2_demo_app(folder,expanded=True)
        try:
            app.run(host='127.0.0.1',port=5120,debug=False,use_reloader=False,threaded=False)
        finally:
            app.config['V2_SCENARIO'].close()
