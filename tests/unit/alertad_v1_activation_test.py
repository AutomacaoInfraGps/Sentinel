from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import alertad_v1_sql_runtime_test as runtime
from scripts.database import activate_alertad_v1 as activation
from scripts.database import rehearse_alertad_v1_selection as selection
from services import alertad_v1_storage as storage

SOURCE=r'C:\ProgramData\Sentinel\AlertAD\data\alertad.db'


class ActivationUnitTests(unittest.TestCase):
    def test_exact_action_and_arguments_without_shell_evaluation(self):
        wrapper=str(activation.ROOT/'services/alertad_v1/scripts/run_worker.ps1')
        args=f'-NoProfile -ExecutionPolicy Bypass -File "{wrapper}" -Database "{SOURCE}" -Settings "C:\\settings.json"'
        parsed=activation.parse_action('powershell.exe',args)
        self.assertEqual(parsed['-database'],SOURCE)
        for extra in (' -Once',' -DryRun',' -InitializeAtEnd',' -SentinelSql',' -Database C:\\other.db'):
            with self.assertRaises(activation.ActivationError): activation.parse_action('powershell.exe',args+extra)
        with self.assertRaises(activation.ActivationError):
            activation.parse_action('powershell.exe','-ec AAA '+args)
        with self.assertRaises(activation.ActivationError): activation.parse_action('cmd.exe',args)

    def test_partial_markers_resume_only_matching_values(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(storage,'CONFIG_PATH',Path(folder)/'config'), \
             patch.object(storage,'REQUIRED_PATH',Path(folder)/'required'), \
             patch.object(storage,'require_source',return_value=storage.origin(SOURCE)):
            activation.write_once(storage.REQUIRED_PATH,{'version':1})
            activation.install_flags(SOURCE)
            before=storage.CONFIG_PATH.read_bytes()
            activation.install_flags(SOURCE)
            self.assertEqual(storage.CONFIG_PATH.read_bytes(),before)
            with self.assertRaises(activation.ActivationError): activation.install_flags(r'C:\other.db')
            self.assertEqual(storage.CONFIG_PATH.read_bytes(),before)


class Cursor(runtime.Cursor):
    def execute(self,sql,params=()):
        if 'pg_try_advisory_xact_lock' in sql:
            self.fake=[(self.db.server.owner is None,)]; return
        return super().execute(sql,params)


class Connection(runtime.Connection):
    def __init__(self,*args,fail_commit=False,**kwargs):
        super().__init__(*args,**kwargs)
        self.identity=('sentinel','sentinel_collector',5433)
        self.fail_commit=fail_commit
        self.commits=0
    def cursor(self): return Cursor(self)
    def commit(self):
        self.commits+=1
        return super().commit()


class ActivationTransportTests(runtime.RuntimeTest):
    test_worker_web_and_lock_lifecycle_transport=None
    test_worker_operations_require_lock_before_data_access=None
    def setUp(self):
        super().setUp()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('CREATE TABLE alertad_v1_cutover(id INTEGER PRIMARY KEY,source_path TEXT,source_digest TEXT)')
            db.commit()
    def connection(self,**kwargs):
        return Connection(self.path,self.server,read_only=False,**kwargs)
    def value(self): return {'version':1,'source':SOURCE,'bundle':selection.bundle()}
    def assert_empty(self):
        with closing(sqlite3.connect(self.path)) as db:
            for table in ('state','cutover','runtime_metadata','collection_checkpoints'):
                self.assertEqual(db.execute('SELECT count(*) FROM alertad_v1_'+table).fetchone(),(0,))
    def test_source_changes_before_commit_roll_back_every_table(self):
        calls=[]
        def source_check():
            calls.append(1)
            if len(calls)==2: raise activation.ActivationError('origem_alterada')
        db=self.connection()
        with self.assertRaises(activation.ActivationError):
            activation.apply_once(db,self.value(),guard=lambda:None,source_check=source_check)
        self.assertEqual(db.commits,0); self.assertTrue(db.closed); self.assert_empty()
    def test_commit_confirmation_loss_does_not_retry(self):
        db=self.connection(fail_commit=True)
        with self.assertRaises(activation.ActivationError) as caught:
            activation.apply_once(db,self.value(),guard=lambda:None,source_check=lambda:None)
        self.assertTrue(caught.exception.uncertain)
        self.assertEqual(db.commits,1); self.assertTrue(db.closed)
        self.assert_empty()
    def test_cleanup_failure_does_not_hide_uncertain_commit(self):
        db=self.connection(fail_commit=True)
        original_close=db.close
        def close():
            original_close()
            raise OSError('synthetic close failure')
        db.close=close
        with self.assertRaises(activation.ActivationError) as caught:
            activation.apply_once(db,self.value(),guard=lambda:None,source_check=lambda:None)
        self.assertTrue(caught.exception.uncertain)
        self.assertEqual(db.commits,1)
    def test_committed_authority_cannot_be_imported_again(self):
        db=self.connection()
        activation.apply_once(db,self.value(),guard=lambda:None,source_check=lambda:None)
        self.assertEqual(db.commits,1)
        second=self.connection()
        with self.assertRaises(ValueError):
            activation.apply_once(second,self.value(),guard=lambda:None,source_check=lambda:None)
        self.assertEqual(second.commits,0)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM alertad_v1_cutover').fetchone(),(1,))
    def test_health_requires_live_generation_and_successful_eventlog_read(self):
        activation.apply_once(self.connection(),self.value(),guard=lambda:None,source_check=lambda:None)
        def factory(*,read_only):
            result=Connection(self.path,self.server,read_only=read_only)
            self.connections.append(result)
            return result
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(storage,'CONFIG_PATH',Path(folder)/'config'), \
             patch.object(storage,'REQUIRED_PATH',Path(folder)/'required'), \
             patch.object(storage,'_connect',factory), \
             patch.dict(os.environ,{'COMPUTERNAME':'RIGEL','SENTINEL_RUNTIME_MODE':'production'}), \
             patch.object(activation,'verify_runtime',return_value=self.value()):
            activation.install_flags(SOURCE)
            first=storage.store(SOURCE,worker=True)
            with first.worker_lock():
                self.assertFalse(activation.health(folder)['ativacao_confirmada'])
                first.record_collection_status(True)
                self.assertTrue(activation.health(folder)['ativacao_confirmada'])
                first.record_collection_status(False)
                self.assertFalse(activation.health(folder)['ativacao_confirmada'])
                first.record_collection_status(True)
            self.assertFalse(activation.health(folder)['ativacao_confirmada'])
            with storage.store(SOURCE,worker=True).worker_lock():
                self.assertFalse(activation.health(folder)['ativacao_confirmada'])


if __name__=='__main__': unittest.main()
