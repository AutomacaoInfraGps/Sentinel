"""Coleta/consumo offline com SQLite temporário e cmdlets AD falsos."""
import copy
from contextlib import closing
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sqlite3
import sys
import tempfile
import unittest
from zipfile import ZipFile

from scripts.export_alertad_capture import export_capture
from scripts.alertad_capture import load_capture
from scripts.preview_admin_monitor import create_demo_app


class AlertADCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name)
        self.source=self.folder/'source'
        self.source.mkdir()
        self.app=create_demo_app(self.source)
        self.scenario=self.app.config['SCENARIO']
        self.directory={'captured_at_utc':self.scenario.now.isoformat(),'accounts':[
            dict(sid=a['SID'],enabled=True,status='ok',checked_at_utc=self.scenario.now.isoformat(),
                 expires_at_utc=(self.scenario.now+timedelta(days=days)).isoformat(),
                 password_last_set_utc=(self.scenario.now-timedelta(days=90)).isoformat(),
                 never_expires=False,must_change=False,locked_out=index==0,
                 locked_at_utc=self.scenario.now.isoformat() if index==0 else None)
            for index,(a,days) in enumerate(zip(self.scenario.accounts,(14,7,3,2,1,0,-4,87)))]}

    def capture(self,**options):
        data=export_capture(self.scenario.store.database_path,self.directory,**options)
        path=self.folder/'capture.json'
        path.write_text(json.dumps(data),encoding='utf-8')
        return load_capture(path)

    def test_export_preserves_source_and_omits_identifiers_addresses_and_free_messages(self):
        path=self.scenario.store.database_path
        original_sid=self.directory['accounts'][0]['sid']
        private_sid='S-1-5-21-111111111-222222222-333333333-9876'
        self.directory['accounts'][0]['sid']=private_sid
        with self.scenario.store._connection(immediate=True) as connection:
            for table,column in [('authentication_events','account_sid'),('lockout_history','account_sid'),('events','member_sid')]:
                connection.execute(f'UPDATE {table} SET {column}=? WHERE {column}=?',(private_sid,original_sid))
            connection.execute("UPDATE authentication_events SET source_computer='PRIVATE-DC',ip_address='10.9.8.7',workstation='PRIVATE-STATION'")
            connection.execute("UPDATE events SET alert_message='PRIVATE-MESSAGE'")
        before=hashlib.sha256(path.read_bytes()).hexdigest()
        data=self.capture()
        serialized=json.dumps(data)
        for value in ['PRIVATE-DC','10.9.8.7','PRIVATE-STATION','PRIVATE-MESSAGE',private_sid,'adm.infra']:
            self.assertNotIn(value,serialized)
        self.assertEqual(before,hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(8,len(data['accounts']))
        self.assertFalse(data['metadata']['truncated'])

    def test_capture_renders_real_counts_expiry_and_history_without_outbound_deliveries(self):
        data=self.capture()
        destination=self.folder/'preview'
        destination.mkdir()
        app=create_demo_app(destination,capture=data)
        client=app.test_client()
        actual=client.get('/api/admin-monitor/ad').json
        original=self.app.test_client().get('/api/admin-monitor/ad').json
        old_counts={a['account_sid']:a['failure_events_today'] for a in original['accounts']}
        new_counts={a['account_sid']:a['failure_events_today'] for a in actual['accounts']}
        for old,new in zip(self.directory['accounts'],data['accounts']):
            self.assertEqual(old_counts[old['sid']],new_counts[new['sid']])
        self.assertEqual('expired',actual['accounts'][6]['password_expiry']['status'])
        self.assertEqual(87,actual['accounts'][7]['password_expiry']['days_remaining'])
        self.assertEqual(1,actual['accounts'][0]['locked_out'])
        self.assertEqual(0,actual['status']['pending_deliveries'])
        page=client.get('/admin-logins?area=ad').get_data(as_text=True)
        self.assertIn('Captura offline anonimizada do AD',page)
        self.assertNotIn('data-simulation="failure"',page)
        self.assertEqual('offline',client.post('/api/admin-monitor/ad-refresh').json['status'])
        self.assertEqual(403,client.post('/simulation',json={}).status_code)
        self.assertTrue(client.get('/api/notifications').json['notifications'])

    def test_unavailable_directory_and_truncation_are_explicit(self):
        self.directory['accounts'][0]['status']='unavailable'
        data=self.capture(max_records=1)
        self.assertTrue(data['metadata']['truncated'])
        self.assertEqual(1,data['metadata']['ad_unavailable'])

    def test_schema5_exports_validity_without_fabricating_missing_histories_or_migrating(self):
        path=self.scenario.store.database_path
        with closing(sqlite3.connect(path)) as connection:
            for table in ('account_alerts','authentication_state','authentication_events',
                          'monitored_accounts','account_lockouts','lockout_history'):
                connection.execute('DROP TABLE '+table)
            connection.execute('PRAGMA user_version=5')
            connection.commit()
        before=hashlib.sha256(path.read_bytes()).hexdigest()
        data=self.capture()
        self.assertEqual(5,data['metadata']['source_schema'])
        self.assertEqual(['authentications','lockouts','alerts'],data['metadata']['unavailable_sections'])
        self.assertEqual([],data['authentications'])
        self.assertEqual(before,hashlib.sha256(path.read_bytes()).hexdigest())
        with closing(sqlite3.connect(path)) as connection:
            self.assertEqual(5,connection.execute('PRAGMA user_version').fetchone()[0])
        destination=self.folder/'capture-schema5'
        destination.mkdir()
        app=create_demo_app(destination,capture=data)
        client=app.test_client()
        result=client.get('/api/admin-monitor/ad').json
        self.assertFalse(result['authentications_available'])
        self.assertFalse(result['lockouts_available'])
        self.assertFalse(result['alerts_available'])
        self.assertTrue(all(a['access_data_available'] is False for a in result['accounts']))
        self.assertEqual(87,result['accounts'][7]['password_expiry']['days_remaining'])
        self.assertEqual(1,result['accounts'][0]['locked_out'])
        page=client.get('/admin-logins?area=ad').get_data(as_text=True)
        self.assertIn('Captura parcial',page)
        self.assertIn('não representam ausência de eventos',page)

    def test_invalid_capture_is_rejected(self):
        data=self.capture()
        for field,value in [('anonymized',False),('window_start_utc','2000-01-01T00:00:00Z')]:
            changed=copy.deepcopy(data)
            changed[field]=value
            path=self.folder/'invalid.json'
            path.write_text(json.dumps(changed),encoding='utf-8')
            with self.assertRaises(ValueError):
                load_capture(path)

    def test_exporter_preflight_reports_schema_without_disclosing_path(self):
        database=self.folder/'PRIVATE-DATABASE.db'
        with closing(sqlite3.connect(database)) as connection:
            connection.execute('PRAGMA user_version=4')
        script=Path(__file__).resolve().parents[2]/'scripts/export_alertad_capture.py'
        result=subprocess.run([sys.executable,'-B',str(script),'--database',str(database),'--check'],
                              capture_output=True,timeout=20)
        text=result.stdout.decode(errors='replace')
        self.assertEqual(1,result.returncode)
        self.assertIn('fase=sqlite_preflight',text)
        self.assertIn('codigo=schema_incompatible',text)
        self.assertIn('encontrado: 4',text)
        self.assertNotIn('PRIVATE-DATABASE',text)
        self.assertNotIn('Traceback',text)

    def test_exporter_reports_invalid_payload_without_disclosing_data(self):
        script=Path(__file__).resolve().parents[2]/'scripts/export_alertad_capture.py'
        result=subprocess.run([sys.executable,'-B',str(script),'--database',str(self.scenario.store.database_path),
            '--output',str(self.folder/'unused.json')],input=b'PRIVATE-INVALID-JSON',capture_output=True,timeout=20)
        text=result.stdout.decode(errors='replace')
        self.assertEqual(1,result.returncode)
        self.assertIn('fase=input_json; codigo=invalid_json',text)
        self.assertNotIn('PRIVATE-INVALID-JSON',text)
        self.assertFalse((self.folder/'unused.json').exists())

    @unittest.skipUnless(os.name=='nt','PowerShell Windows necessário')
    def test_powershell_collector_with_fake_ad_produces_anonymized_zip(self):
        script=Path(__file__).resolve().parents[2]/'scripts/collect_alertad_preview.ps1'
        shell=Path(os.environ.get('SystemRoot',r'C:\Windows'))/'System32/WindowsPowerShell/v1.0/powershell.exe'
        scope=self.folder/'scope.json'
        scope.write_text(json.dumps(dict(assinatura='AlertAD-Autenticacoes',contas=self.scenario.accounts)),encoding='utf-8')
        quote=lambda value: "'"+str(value).replace("'","''")+"'"
        command="""
$ErrorActionPreference='Stop'
function Import-Module { param($Name,$ErrorAction) if ($Name -ne 'ActiveDirectory') { throw 'unexpected module' } }
function Get-ADDomain { param($ErrorAction) [PSCustomObject]@{PDCEmulator='synthetic.invalid'} }
function Get-ADUser { param($Identity,$Server,$Properties,$ErrorAction)
    [PSCustomObject]@{Enabled=$true;PasswordNeverExpires=$false;LockedOut=$false;lockoutTime=0;
        pwdLastSet=[DateTime]::UtcNow.AddDays(-76).ToFileTimeUtc();
        'msDS-UserPasswordExpiryTimeComputed'=[DateTime]::UtcNow.AddDays(14).ToFileTimeUtc()} }
"""
        command+=f'& {quote(script)} -AccountScope {quote(scope)} -Database {quote(self.scenario.store.database_path)} -PythonPath {quote(sys.executable)} -OutputDirectory {quote(self.folder/"exports")}'
        result=subprocess.run([str(shell),'-NoProfile','-Command',command],capture_output=True,timeout=60)
        self.assertEqual(0,result.returncode,result.stderr.decode(errors='replace'))
        archives=list((self.folder/'exports').glob('*.zip'))
        self.assertEqual(1,len(archives))
        with ZipFile(archives[0]) as archive:
            data=json.loads(archive.read('capture.json'))
        self.assertEqual(8,data['metadata']['ad_success'])
        self.assertNotIn('adm.infra',json.dumps(data))
        self.assertTrue(Path(str(archives[0])+'.sha256').is_file())
