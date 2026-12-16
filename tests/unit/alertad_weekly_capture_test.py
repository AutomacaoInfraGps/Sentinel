"""Resumo semanal local, com limites de dia e ausencia de dados explicitos."""
from contextlib import closing
from datetime import datetime,timezone
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from services.alertad_v1.src.alertad.persistence import EventStore


class WeeklyCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name)
        self.script=Path(__file__).resolve().parents[2]/'scripts/collect_alertad_weekly.ps1'
        embedded=self.script.read_text(encoding='utf-8').split("$collector = @'\n",1)[1].rsplit("\n'@",1)[0]
        self.namespace={'__name__':'weekly_test'}
        exec(compile(embedded,str(self.script),'exec'),self.namespace)
        self.store=EventStore(self.folder/'source.db',database_mode='dry_run')
        self.sid='S-1-5-21-111111111-222222222-333333333-1101'
        self.other='S-1-5-21-111111111-222222222-333333333-1102'
        self.store.sync_monitored_accounts([dict(SID=self.sid,SamAccountName='PRIVATE.SERVICE',Enabled=True),
                                           dict(SID=self.other,SamAccountName='PRIVATE.OTHER',Enabled=True)])
        self.index=0

    def add(self,at,*,sid=None,outcome='failure',event_id=4771,count=1,ip='192.0.2.10'):
        with self.store._connection(immediate=True) as c:
            for _ in range(count):
                self.index+=1
                c.execute('INSERT INTO authentication_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (f'event-{self.index}',sid or self.sid,event_id,at,at,self.index,'PRIVATE-DC',outcome,
                     '0x18' if outcome=='failure' else '0x0',None,ip,'PRIVATE-STATION','3','NTLM',0,'[]'))

    def collect(self):
        return self.namespace['collect'](self.store.database_path,'private.service',self.folder/'out','2026-11-22','2026-11-28')

    def test_inclusive_brazilian_dates_and_next_day_exclusion(self):
        self.add('2026-11-22T02:59:59.999999+00:00')  # 21/11 Brasilia.
        self.add('2026-11-22T03:00:00+00:00')
        self.add('2026-11-29T02:59:59.999999+00:00')
        self.add('2026-11-29T03:00:00+00:00')
        _,_,meta=self.collect()
        self.assertEqual(2,meta['records'])
        self.assertEqual(7,len(meta['daily']))
        self.assertEqual(1,meta['daily'][0]['failure_records'])
        self.assertEqual(1,meta['daily'][-1]['failure_records'])
        self.assertEqual('2026-11-22T03:00:00+00:00',meta['start_utc_inclusive'])
        self.assertEqual('2026-11-29T03:00:00+00:00',meta['end_utc_exclusive'])

    def test_missing_days_are_null_and_distinct_from_zero_observed_failures(self):
        self.add('2026-11-23T14:00:00+00:00',outcome='success',event_id=4624)
        self.add('2026-11-25T14:00:00+00:00',sid=self.other)
        target,_,meta=self.collect()
        days={d['day']:d for d in meta['daily']}
        self.assertEqual(0,days['2026-11-23']['failure_records'])
        self.assertIsNone(days['2026-11-24']['failure_records'])
        self.assertEqual('no_retained_database_records',days['2026-11-24']['database_coverage'])
        self.assertIsNone(days['2026-11-25']['failure_records'])
        self.assertEqual('has_retained_records',days['2026-11-25']['database_coverage'])
        self.assertEqual('no_retained_account_records',days['2026-11-25']['account_coverage'])
        with ZipFile(target) as z:
            rows=list(csv.DictReader(io.StringIO(z.read('daily.csv').decode('utf-8-sig'))))
        self.assertEqual('',rows[2]['Falhas'])
        self.assertEqual('0',rows[1]['Falhas'])

    def test_daily_types_peak_and_aliases_across_days(self):
        self.add('2026-11-22T14:00:00+00:00',event_id=4771,count=2)
        self.add('2026-11-22T14:00:10+00:00',event_id=4776,count=3)
        self.add('2026-11-23T14:00:00+00:00',ip='::ffff:192.0.2.10')
        target,digest,meta=self.collect()
        self.assertEqual(5,meta['daily'][0]['failure_records'])
        self.assertEqual(3,meta['daily'][0]['max_failure_records_one_event_id'])
        self.assertEqual(5,meta['daily'][0]['peak_failure_records_minute'])
        self.assertEqual('2026-11-22 11:00',meta['daily'][0]['peak_minute'])
        with ZipFile(target) as z:
            self.assertEqual({'metadata.json','daily.csv','minutes.csv','origins.csv'},set(z.namelist()))
            text='\n'.join(z.read(name).decode('utf-8-sig') for name in z.namelist())
            origins=list(csv.DictReader(io.StringIO(z.read('origins.csv').decode('utf-8-sig'))))
        self.assertEqual(1,len({r['IP_alias'] for r in origins}))
        for private in ('PRIVATE','192.0.2.10',self.sid,self.other):self.assertNotIn(private,text)
        self.assertEqual(digest,hashlib.sha256(target.read_bytes()).hexdigest())

    def test_totals_above_old_cap_preserve_database_and_current_disabled_account(self):
        self.add('2026-11-26T14:00:00+00:00',count=50001)
        with self.store._connection(immediate=True) as c:c.execute('UPDATE monitored_accounts SET enabled=0 WHERE account_sid=?',(self.sid,))
        before=hashlib.sha256(self.store.database_path.read_bytes()).hexdigest()
        _,_,meta=self.collect()
        self.assertEqual(50001,meta['records'])
        self.assertFalse(meta['truncated'])
        self.assertFalse(meta['account_enabled_now'])
        self.assertEqual(before,hashlib.sha256(self.store.database_path.read_bytes()).hexdigest())

    def test_schema_and_missing_account_errors_are_explicit(self):
        with self.assertRaisesRegex(ValueError,'account_not_found'):
            self.namespace['collect'](self.store.database_path,'MISSING',self.folder/'out','2026-11-22','2026-11-28')
        with closing(sqlite3.connect(self.store.database_path)) as c:c.execute('PRAGMA user_version=5')
        with self.assertRaisesRegex(ValueError,'weekly_requires_schema7'):self.collect()

    @unittest.skipUnless(os.name=='nt','PowerShell Windows necessário')
    def test_native_powershell_produces_weekly_zip_without_source_identifiers(self):
        self.add('2026-11-26T14:00:00+00:00')
        shell=Path(os.environ.get('SystemRoot',r'C:\Windows'))/'System32/WindowsPowerShell/v1.0/powershell.exe'
        result=subprocess.run([str(shell),'-NoProfile','-ExecutionPolicy','Bypass','-File',str(self.script),
            '-Database',str(self.store.database_path),'-PythonPath',sys.executable,
            '-OutputDirectory',str(self.folder/'native'),'-AccountName','PRIVATE.SERVICE'],capture_output=True,timeout=40)
        output=result.stdout.decode(errors='replace')+result.stderr.decode(errors='replace')
        self.assertEqual(0,result.returncode,output)
        self.assertNotIn('PRIVATE',output)
        self.assertIn('N/D',output)
        self.assertEqual(1,len(list((self.folder/'native').glob('*.zip'))))
