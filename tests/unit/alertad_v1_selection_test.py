from contextlib import closing, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import alertad_v1_sql_runtime_test as runtime
from scripts import run_alertad_v1_sql as launcher
from scripts.database import alertad_v1_cutover as cutover
from scripts.database import rehearse_alertad_v1_selection as selection_rehearsal
from services import alertad_v1_storage as storage
from services import alertad_monitoring, alertad_notifications
from services.alertad_v1_schema import COLUMNS
from scripts.database.rehearse_alertad_v1_core import seed
from tools.manual import build_alertad_v1_cutover_sql as ddl

SOURCE=r'C:\ProgramData\Sentinel\AlertAD\data\alertad.db'


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name)
        for patcher in (patch.object(storage,'CONFIG_PATH',self.folder/'config.json'),
                        patch.object(storage,'REQUIRED_PATH',self.folder/'required.json'),
                        patch.dict(os.environ,{'COMPUTERNAME':'RIGEL','SENTINEL_RUNTIME_MODE':'production'})):
            patcher.start(); self.addCleanup(patcher.stop)
    def select(self):
        storage.CONFIG_PATH.write_text(json.dumps({'backend':'postgresql','origin':SOURCE}),encoding='utf-8')
        storage.REQUIRED_PATH.write_text('{"version":1}',encoding='utf-8')
    def test_flags_are_absent_or_complete_and_bound(self):
        self.assertIsNone(storage.selection())
        self.select()
        self.assertEqual(storage.require_source(SOURCE.upper()),storage.origin(SOURCE))
        with self.assertRaises(storage.CoreError): storage.require_source(r'C:\other.db')
        storage.CONFIG_PATH.unlink()
        with self.assertRaises(storage.CoreError): storage.selection()
    def test_corrupt_duplicate_and_wrong_identity_fail_closed(self):
        self.select()
        for raw in ('{"version":true}','{"version":1,"version":1}','{}','x'):
            storage.REQUIRED_PATH.write_text(raw)
            with self.assertRaises(storage.CoreError): storage.selection()
        self.select()
        with patch.dict(os.environ,{'COMPUTERNAME':'OTHER'}):
            with self.assertRaises(storage.CoreError): storage.selection()
    def test_default_web_routes_selection_and_authorization(self):
        self.select()
        config={'alertad':{'enabled':True,'sqlite_path':SOURCE}}
        with patch.object(storage,'reader',side_effect=storage.CoreError('synthetic')) as reader:
            with self.assertRaises(storage.CoreError):
                alertad_monitoring.monitor_data(config,authorized=True,environ={})
            self.assertEqual(alertad_notifications.load_alertad_notifications(config,authorized=True,environ={}),[])
            count=reader.call_count
            self.assertEqual(alertad_notifications.load_alertad_notifications(config,authorized=False,environ={}),[])
            with self.assertRaises(PermissionError): alertad_monitoring.monitor_data(config,authorized=False,environ={})
            self.assertEqual(reader.call_count,count)
        with patch.object(storage,'refresh',return_value={'status':'synthetic'}) as refresh:
            self.assertEqual(alertad_monitoring.manual_refresh_data(config,authorized=True,environ={})['status'],'synthetic')
            self.assertEqual(refresh.call_count,1)
    def test_launcher_refuses_unselected_reset_and_protected_export(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(launcher.main(['status',SOURCE]),2)
            self.select()
            self.assertEqual(launcher.main(['worker',SOURCE,'--settings','not-read','--initialize-at-end']),2)
            self.assertEqual(launcher.main(['init-db',SOURCE]),2)
            self.assertEqual(launcher.main(['report',SOURCE,str(storage.CONFIG_PATH)]),2)
        self.assertEqual(storage.selection(),storage.origin(SOURCE))
    def test_composed_ddl_is_reproducible_and_transactional(self):
        raw=ddl.build()
        self.assertEqual(ddl.TARGET.read_text(encoding='utf-8'),raw)
        self.assertEqual(raw.count('\nCOMMIT;'),1)
        self.assertIn("current_database() <> 'sentinel'",raw)
        self.assertIn('sentinel_alertad_v1_selection_',raw)
        self.assertIn('E:/Sentinel/PostgreSQL/data',raw)
    def test_order_allocator_preserves_large_gaps_and_rejects_overflow(self):
        sample=selection_rehearsal.bundle()
        self.assertEqual(cutover.next_order(sample),43)
        sample['tables']['runtime_metadata'][0][0]=2**63-1
        with self.assertRaises(ValueError): cutover.next_order(sample)
        sample['tables']['runtime_metadata'][0][0]=-1
        sample['tables']['collection_checkpoints']=[]
        self.assertEqual(cutover.next_order(sample),1)


class SqlSelectionTest(runtime.RuntimeTest):
    # Run only the new selection test here; original runtime tests have their own suite.
    test_worker_web_and_lock_lifecycle_transport=None
    test_worker_operations_require_lock_before_data_access=None
    def test_final_transport_and_default_selection_end_to_end(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('CREATE TABLE alertad_v1_cutover(id INTEGER PRIMARY KEY,source_path TEXT,source_digest TEXT)')
            db.commit()
        class Cursor(runtime.Cursor):
            def execute(self,sql,params=()):
                if 'pg_try_advisory_xact_lock' in sql:
                    self.fake=[(self.db.server.owner is None,)]; return
                return super().execute(sql,params)
        class Connection(runtime.Connection):
            def cursor(self): return Cursor(self)
        def factory(*,read_only):
            connection=Connection(self.path,self.server,read_only=read_only)
            self.connections.append(connection)
            return connection
        import re
        with patch.object(selection_rehearsal,'DATABASE',re.compile(re.escape(runtime.DATABASE))), \
             patch.dict(os.environ,{'COMPUTERNAME':'RIGEL','SENTINEL_RUNTIME_MODE':'production'}):
            result=selection_rehearsal.exercise(runtime.DATABASE,factory)
        self.assertTrue(all(result.values()))
    def test_selected_transport_receipt_failure_and_cli(self):
        seed(runtime.DATABASE,self.factory)
        with tempfile.TemporaryDirectory() as folder:
            config,required=Path(folder)/'config',Path(folder)/'required'
            config.write_text(json.dumps({'backend':'postgresql','origin':SOURCE}))
            required.write_text('{"version":1}')
            with closing(sqlite3.connect(self.path)) as db:
                db.execute('CREATE TABLE alertad_v1_cutover(id INTEGER PRIMARY KEY,source_path TEXT,source_digest TEXT)')
                db.execute('INSERT INTO alertad_v1_cutover VALUES(1,?,?)',(storage.origin(SOURCE),'0'*64)); db.commit()
            with patch.object(storage,'CONFIG_PATH',config),patch.object(storage,'REQUIRED_PATH',required), \
                 patch.object(storage,'DATABASE',runtime.DATABASE),patch.object(storage,'_connect',self.factory), \
                 patch.dict(os.environ,{'COMPUTERNAME':'RIGEL','SENTINEL_RUNTIME_MODE':'production'}):
                with redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(launcher.main(['status',SOURCE]),0)
                self.assertIn('sent',out.getvalue())
                worker=storage.store(SOURCE,worker=True)
                with worker.worker_lock():
                    self.assertEqual(worker.event_count(),0)
                reader=storage.reader(SOURCE)
                self.assertEqual(reader.list_recent(limit=10),())
                with closing(sqlite3.connect(self.path)) as db:
                    db.execute('UPDATE alertad_v1_cutover SET source_path=?',('wrong',)); db.commit()
                with self.assertRaisesRegex(storage.CoreError,'proveniencia_divergente'):
                    storage.store(SOURCE).event_count()


if __name__=='__main__': unittest.main()
