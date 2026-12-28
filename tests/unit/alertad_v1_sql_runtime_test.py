from contextlib import closing
import sqlite3
import threading
import unittest

import alertad_v1_sql_core_test as transport
from scripts.database import rehearse_alertad_v1_runtime as rehearsal
from services.alertad_v1_sql_worker import IsolatedWorkerStore
from services.alertad_v1_sql_core import CoreError
from services.alertad_v1.src.alertad.worker import WorkerAlreadyRunningError

DATABASE='sentinel_alertad_v1_runtime_20261228_080000_001'


class Server:
    def __init__(self):
        self.mutex=threading.Lock()
        self.owner=None
        self.next_pid=10000


class Cursor(transport.SqlCursor):
    def execute(self,statement,parameters=()):
        self.fake=None
        server=self.db.server
        if 'pg_try_advisory_lock' in statement:
            with server.mutex:
                acquired=server.owner in (None,self.db.pid)
                if acquired: server.owner=self.db.pid
            self.fake=[(acquired,)]; return
        if 'pg_advisory_unlock' in statement:
            with server.mutex:
                acquired=server.owner==self.db.pid
                if acquired: server.owner=None
            self.fake=[(acquired,)]; return
        if 'FROM pg_catalog.pg_locks' in statement:
            with server.mutex: self.fake=[(server.owner==parameters[0],)]
            return
        statement=statement.replace(' FOR SHARE','').replace('pg_backend_pid()',str(self.db.pid))
        return super().execute(statement,parameters)


class Connection(transport.SqlConnection):
    def __init__(self,path,server,*,read_only):
        super().__init__(path,read_only=read_only,identity=(DATABASE,'sentinel_collector',5433))
        self.server=server
        with server.mutex:
            self.pid=server.next_pid; server.next_pid+=1
    def cursor(self): return Cursor(self)
    def close(self):
        super().close()
        with self.server.mutex:
            if self.server.owner==self.pid: self.server.owner=None


class RuntimeTest(unittest.TestCase):
    def setUp(self):
        transport.CoreTest.setUp(self)
        self.server=Server()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('CREATE TABLE alertad_v1_worker_fence(id INTEGER PRIMARY KEY,epoch INTEGER,owner_pid INTEGER)')
            db.execute('INSERT INTO alertad_v1_worker_fence VALUES(1,0,NULL)')
            db.commit()
    def factory(self,*,read_only):
        connection=Connection(self.path,self.server,read_only=read_only)
        self.connections.append(connection)
        return connection
    def probe(self):
        store=IsolatedWorkerStore(DATABASE,connection_factory=self.factory)
        try:
            with store.worker_lock(): pass
            return True
        except WorkerAlreadyRunningError: return False

    def test_worker_web_and_lock_lifecycle_transport(self):
        report=rehearsal.exercise(DATABASE,self.factory,self.probe)
        self.assertTrue(all(report.values()))
        self.assertIsNone(self.server.owner)
        self.assertTrue(all(connection.closed for connection in self.connections))

    def test_worker_operations_require_lock_before_data_access(self):
        store=IsolatedWorkerStore(DATABASE,connection_factory=self.factory)
        with self.assertRaisesRegex(CoreError,'worker_lock_ausente'): store.event_count()
        self.assertEqual(self.connections,[])


if __name__=='__main__': unittest.main()
