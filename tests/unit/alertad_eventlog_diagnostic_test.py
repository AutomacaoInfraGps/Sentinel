"""Diagnostico de APIs com Event Log falso, sem ler logs Windows reais."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'services/alertad_v1/src'))
from services.alertad_v1.tests.test_event_source import FakePyWin32Api
from services.alertad_v1.src.alertad.persistence import EventStore


class NativeError(Exception):
    winerror=1734


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.script=ROOT/'scripts/diagnose_alertad_eventlog.ps1'
        code=self.script.read_text(encoding='utf-8').split("$probe = @'\n",1)[1].rsplit("\n'@",1)[0]
        self.namespace={'__name__':'diagnostic_test'}
        exec(compile(code,str(self.script),'exec'),self.namespace)
        self.store=EventStore(self.root/'test.db',database_mode='dry_run')
        self.settings=self.root/'settings.json'
        self.settings.write_text(json.dumps(dict(event_batch_size=500)),encoding='utf-8')
        self.log=self.root/'test.jsonl'
        self.log.write_text(json.dumps(dict(timestamp_utc='2026-11-30T19:20:00+00:00',
            message='event_source_read_failed windows_error=1734'))+'\n',encoding='utf-8')

    def run_probe(self,api):
        output=io.StringIO()
        with redirect_stdout(output):
            results=self.namespace['diagnose'](ROOT/'services/alertad_v1',self.store.database_path,
                self.settings,self.log,api=api)
        return results,output.getvalue()

    def test_distinguishes_evtnext_failure_and_does_not_modify_database_or_config(self):
        class BusyApi(FakePyWin32Api):
            def EvtNext(self,result,count,timeout,flags):
                if count>10:
                    raise NativeError('private data must not be printed')
                return super().EvtNext(result,count,timeout,flags)
        before=hashlib.sha256(self.store.database_path.read_bytes()).hexdigest()
        settings=self.settings.read_bytes()
        results,output=self.run_probe(BusyApi())
        self.assertEqual('EvtNext',results[0]['failed_api'])
        self.assertEqual(1734,results[0]['native_error'])
        self.assertEqual('OK',results[-1]['status'])
        self.assertNotIn('private data',output)
        self.assertNotIn('<Event',output)
        self.assertIn('2026-11-30T19:20:00+00:00',output)
        self.assertEqual(settings,self.settings.read_bytes())
        self.assertEqual(before,hashlib.sha256(self.store.database_path.read_bytes()).hexdigest())

    def test_distinguishes_evtquery_failure_from_batch_size(self):
        class QueryApi(FakePyWin32Api):
            def EvtQuery(self,*args,**kwargs):
                raise NativeError('private error')
        results,_=self.run_probe(QueryApi())
        self.assertTrue(all(result['failed_api']=='EvtQuery' for result in results))
        self.assertTrue(all(result['next_sizes']==[] for result in results))

    def test_recovered_bookmark_is_not_reported_as_final_failure(self):
        from alertad.event_source import WindowsEventLogSource,PyWin32EventLogBackend
        from contextlib import closing
        import sqlite3
        api=FakePyWin32Api()
        page=WindowsEventLogSource(backend=PyWin32EventLogBackend(api=api)).read_new_events(None,limit=30)
        checkpoint=page.events[-1].checkpoint
        with closing(sqlite3.connect(self.store.database_path)) as c:
            c.execute('INSERT INTO collection_checkpoints(source,value,generation,sequence,updated_at_utc) VALUES(?,?,?,?,?)',
                      (checkpoint.source,checkpoint.value,checkpoint.generation,checkpoint.sequence,'2026-12-01T10:23:58+00:00'))
            c.commit()
        class MissingBookmark(FakePyWin32Api):
            def EvtSeek(self,*args,**kwargs):
                error=NativeError('private bookmark error')
                error.winerror=1168
                raise error
        results,_=self.run_probe(MissingBookmark())
        self.assertTrue(all(row['status']=='OK' for row in results))
        self.assertTrue(all(row['failed_api'] is None for row in results))
        self.assertTrue(all(row['recovered_api_errors']==[dict(api='EvtSeek',windows_error=1168)] for row in results))

    def test_native_powershell_syntax_without_execution(self):
        path=str(self.script).replace("'","''")
        command="$tokens=$null; $parseErrors=$null; [void][System.Management.Automation.Language.Parser]::ParseFile('"+path+"',[ref]$tokens,[ref]$parseErrors); if ($parseErrors.Count) { exit 1 }"
        result=subprocess.run(['powershell.exe','-NoProfile','-Command',command],capture_output=True,text=True,timeout=30)
        self.assertEqual(0,result.returncode,result.stderr)
