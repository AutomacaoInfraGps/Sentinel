"""Coleta focada nas cinco contas por alertas; nenhum servidor ou canal real."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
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


class CorrelationCaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name)
        self.script=Path(__file__).resolve().parents[2]/'scripts/collect_alertad_correlation.ps1'
        source=self.script.read_text(encoding='utf-8')
        embedded=source.split("$collector = @'\n",1)[1].rsplit("\n'@",1)[0]
        self.namespace={'__name__':'correlation_capture_test'}
        exec(compile(embedded,str(self.script),'exec'),self.namespace)
        self.now=datetime(2026,11,26,14,tzinfo=timezone.utc)
        self.start=(self.now-timedelta(hours=1)).isoformat()
        self.end=(self.now+timedelta(hours=1)).isoformat()
        self.store=EventStore(self.folder/'source.db',database_mode='dry_run')
        self.accounts=[dict(SID=f'S-1-5-21-111111111-222222222-333333333-{1101+i}',
                            SamAccountName=f'PRIVATE.ACCOUNT.{i}',Enabled=True) for i in range(7)]
        self.store.sync_monitored_accounts(self.accounts)
        with self.store._connection(immediate=True) as connection:
            for index,count in enumerate((6,5,4,3,2,1,10)):
                account=self.accounts[index]
                for n in range(count):
                    self.store._add_account_alert(connection,key=f'alert-{index}-{n}',sid=account['SID'],
                        name=account['SamAccountName'],kind='critical',severity='critical',at=self.now,
                        source='PRIVATE-DC',channels=(),failure_count=3)
            connection.execute('UPDATE monitored_accounts SET enabled=0 WHERE account_sid=?',(self.accounts[6]['SID'],))
        self.add_events(0,3)
        self.add_events(1,2)
        self.add_events(5,20)  # Mais eventos, menos alertas: não deve integrar o top 5.

    def add_events(self,account_index,count,start=0):
        sid=self.accounts[account_index]['SID']
        with self.store._connection(immediate=True) as connection:
            connection.executemany('INSERT INTO authentication_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                ((f'event-{account_index}-{n}',sid,(4625,4771,4776)[n%3],self.now.isoformat(),
                  (self.now+timedelta(seconds=1)).isoformat(),n+1,'PRIVATE-DC','failure','0x18',None,
                  '::ffff:192.0.2.10' if n%2 else '192.0.2.10','PRIVATE-STATION','3',
                  'PRIVATE-PACKAGE',0,'[]') for n in range(start,start+count)))

    def collect(self):
        return self.namespace['collect'](self.store.database_path,5,self.folder/'exports',self.start,self.end)

    def read(self,target):
        with ZipFile(target) as archive:
            self.assertEqual({'metadata.json','events.jsonl'},set(archive.namelist()))
            metadata=json.loads(archive.read('metadata.json'))
            rows=[json.loads(line) for line in archive.read('events.jsonl').splitlines()]
        return metadata,rows

    def test_ranking_uses_alerts_and_excludes_disabled_accounts_and_high_raw_event_count(self):
        target,digest,metadata=self.collect()
        self.assertEqual([6,5,4,3,2],[row['alerts'] for row in metadata['ranking']])
        self.assertEqual(5,metadata['accounts'])
        self.assertEqual(5,metadata['records'])
        self.assertEqual(digest,hashlib.sha256(target.read_bytes()).hexdigest())
        self.assertTrue(Path(str(target)+'.sha256').is_file())
        self.assertEqual(5,len(self.read(target)[1]))

    def test_aliases_preserve_relations_and_omit_source_identifiers(self):
        target,_,_=self.collect()
        metadata,rows=self.read(target)
        serialized=json.dumps(metadata)+json.dumps(rows)
        for value in ('PRIVATE-DC','PRIVATE-STATION','PRIVATE-PACKAGE','PRIVATE.ACCOUNT',
                      '192.0.2.10',self.accounts[0]['SID']):
            self.assertNotIn(value,serialized)
        self.assertEqual(1,len({row['ip'] for row in rows}))
        self.assertEqual(1,len({row['source_host'] for row in rows}))
        self.assertEqual(1,len({row['workstation'] for row in rows}))
        self.assertNotEqual(rows[0]['source_host'],rows[0]['workstation'])
        self.assertTrue(all(row['event_record_id']>0 and row['received_at_utc'] for row in rows))
        self.assertEqual(len(rows),len({row['event_key'] for row in rows}))

    def test_explicit_account_is_selected_without_alert_ranking_and_includes_context(self):
        sid=self.accounts[5]['SID']
        with self.store._connection(immediate=True) as connection:
            connection.execute('INSERT INTO lockout_history VALUES (?,?,?,?,?)',
                ('local-lock',sid,self.now.isoformat(),'4740','PRIVATE-DC'))
        target,_,metadata=self.namespace['collect'](self.store.database_path,5,self.folder/'specific',
            self.start,self.end,self.accounts[5]['SamAccountName'].lower())
        self.assertEqual('explicit_account_name',metadata['selection'])
        self.assertEqual(1,metadata['accounts'])
        self.assertEqual(20,metadata['records'])
        self.assertEqual(1,metadata['ranking'][0]['alerts'])
        self.assertEqual(1,len(metadata['context']['lockouts']))
        self.assertEqual(1,len(metadata['context']['alerts']))
        _,rows=self.read(target)
        self.assertEqual({'conta.001'},{row['account'] for row in rows})
        self.assertEqual(rows[0]['source_host'],metadata['context']['lockouts'][0]['source_host'])
        self.assertNotIn('PRIVATE',json.dumps(metadata)+json.dumps(rows))

    def test_missing_explicit_account_does_not_fall_back_to_ranking(self):
        with self.assertRaisesRegex(ValueError,'account_not_found_or_ambiguous'):
            self.namespace['collect'](self.store.database_path,5,self.folder/'missing',
                self.start,self.end,'ACCOUNT-NOT-IN-DATABASE')
        self.assertEqual([],list((self.folder/'missing').glob('*.zip*')))

    def test_timezone_and_explicit_window_exclude_events_outside_interval(self):
        target,_,metadata=self.namespace['collect'](self.store.database_path,5,self.folder/'window',
            '2026-11-26T09:30:00-03:00','2026-11-26T10:00:00-03:00',self.accounts[0]['SamAccountName'])
        self.assertEqual(0,metadata['records'])
        self.assertEqual('2026-11-26T12:30:00+00:00',metadata['window_start_utc'])
        self.assertEqual([],self.read(target)[1])

    def test_export_has_no_50000_record_cap_and_does_not_modify_source(self):
        self.add_events(0,50001,start=3)
        path=self.store.database_path
        before=hashlib.sha256(path.read_bytes()).hexdigest()
        target,_,metadata=self.collect()
        self.assertEqual(50006,metadata['records'])
        self.assertFalse(metadata['truncated'])
        self.assertEqual(50006,len(self.read(target)[1]))
        self.assertEqual(before,hashlib.sha256(path.read_bytes()).hexdigest())

    def test_schema5_is_rejected_without_migration_or_partial_archive(self):
        with closing(sqlite3.connect(self.store.database_path)) as connection:
            connection.execute('PRAGMA user_version=5')
        with self.assertRaisesRegex(ValueError,'correlation_requires_schema7'):
            self.collect()
        self.assertEqual([],list((self.folder/'exports').glob('*.zip*')))

    @unittest.skipUnless(os.name=='nt','PowerShell Windows necessário')
    def test_native_powershell_collector_runs_locally_and_keeps_names_out_of_console(self):
        shell=Path(os.environ.get('SystemRoot',r'C:\Windows'))/'System32/WindowsPowerShell/v1.0/powershell.exe'
        result=subprocess.run([str(shell),'-NoProfile','-ExecutionPolicy','Bypass','-File',str(self.script),
            '-Database',str(self.store.database_path),'-PythonPath',sys.executable,
            '-OutputDirectory',str(self.folder/'native')],capture_output=True,timeout=40)
        output=result.stdout.decode(errors='replace')+result.stderr.decode(errors='replace')
        self.assertEqual(0,result.returncode,output)
        self.assertNotIn('PRIVATE',output)
        archives=list((self.folder/'native').glob('*.zip'))
        self.assertEqual(1,len(archives))
        self.assertEqual(5,self.read(archives[0])[0]['accounts'])
