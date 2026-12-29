from contextlib import contextmanager
from pathlib import Path
import re
import json
import threading
from datetime import timedelta
from time import monotonic
import time
from unittest.mock import patch
from unittest.mock import Mock
import unittest

from services import alertad_v2_worker_lease as lease
from services import alertad_v2_capture_sql as core
from services.alertad_v2_effects_sql import PostgresIntegratedEffects
from services.alertad_v2_directory_sql import PostgresDirectoryTasks, PostgresCommandMailbox
from services.alertad_v2_publication_sql import PostgresPublication
from services.alertad_v2_sql_runtime import SQLWorker
from services.alertad_v2.src.alertad_v2.simulated import SimulatedLog
from services.alertad_v2.src.alertad_v2.contracts import Envelope
from tests.unit import alertad_v2_publication_sql_test as publication
from scripts.database import rehearse_alertad_v2_runtime as runtime_proof

DATABASE = 'sentinel_alertad_v2_runtime_20261229_120000_001'


class Registry:
    def __init__(self):
        self.next_pid, self.owner = 100, None
        self.transactions = threading.RLock()


class Cursor(publication.Cursor):
    def execute(self, sql, params=()):
        # Match psycopg's binding contract even for an empty params tuple.
        if params is not None and re.search(r'%(?![%sbt])', sql):
            raise ValueError('unsupported bound placeholder')
        if sql.startswith('SELECT pg_try_advisory_lock'):
            allowed = self.db.registry.owner in (None, self.db.pid)
            if allowed:
                self.db.registry.owner = self.db.pid
            self.fake = [(allowed,)]
            return
        if sql.startswith('SELECT pg_advisory_unlock'):
            allowed = self.db.registry.owner == self.db.pid
            if allowed:
                self.db.registry.owner = None
            self.fake = [(allowed,)]
            return
        if sql == lease.HELD:
            self.fake = [(self.db.registry.owner == params[0],)]
            return
        super().execute(sql.replace(' FOR SHARE', ''), params)


class Connection(publication.Connection):
    def __init__(self, path, registry):
        super().__init__(path)
        self.database, self.registry = DATABASE, registry
        self.pid = registry.next_pid
        registry.next_pid += 1
        self.raw.create_function('pg_backend_pid', 0, lambda: self.pid)

    def cursor(self):
        return Cursor(self)

    def commit(self):
        self.raw.commit()

    def __enter__(self):
        # Serial transport for local SQLite; actual PostgreSQL contention is native only.
        self.registry.transactions.acquire()
        return self

    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.registry.transactions.release()

    def close(self):
        if self.registry.owner == self.pid:
            self.registry.owner = None
        super().close()


class RuntimeSQLTests(unittest.TestCase):
    def setUp(self):
        publication.PublicationSQLTests.setUp(self)
        self.registry = Registry()
        self.factory = lambda: Connection(self.dest, self.registry)
        root = Path(__file__).resolve().parents[2]
        ddl = (root/'scripts/database/sql/069_alertad_v2_runtime.sql').read_text(encoding='utf-8')
        with self.factory() as connection:
            for name, body in re.findall(r'CREATE TABLE ([\w.]+)\s*\((.*?)\);', ddl, re.S):
                connection.raw.execute('CREATE TABLE '+name.replace('operacional.','')+' ('+body.replace('operacional.','')+')')
            connection.raw.execute('INSERT INTO alertad_v2_worker_fence VALUES (1,1,0,NULL,NULL)')
        # Bootstrap only synthetic scope before testing ownership. The real native
        # wrapper clones a fully initialized publication isolate instead.
        with self.factory() as connection:
            import json
            connection.raw.execute('INSERT INTO alertad_v2_scope_versions VALUES (1,?)', (json.dumps(publication.proof.SCOPE),))
            connection.raw.execute('INSERT INTO alertad_v2_scope_head VALUES (1,1)')
            for order, (sid, name) in enumerate(publication.proof.parse_scope(publication.proof.SCOPE).accounts.items(), 1):
                connection.raw.execute('INSERT INTO alertad_v2_scope_accounts VALUES (?,?,?,?)', (1, order, sid, name))

    def test_another_worker_is_rejected_and_release_preserves_new_generation(self):
        old = lease.WorkerLease(DATABASE, self.factory).acquire()
        self.addCleanup(old.release)
        with self.assertRaises(core.CaptureSQLError) as error:
            lease.WorkerLease(DATABASE, self.factory).acquire()
        self.assertEqual(error.exception.code, 'worker_ja_executando')
        with old.db.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_unlock(%s::integer,%s::integer)', (lease.NAMESPACE, lease.RESOURCE))
        old.db.commit()
        new = lease.WorkerLease(DATABASE, self.factory).acquire()
        self.addCleanup(new.release)
        with self.assertRaises(core.CaptureSQLError):
            old.assert_active()
        old.release()
        new.assert_active()
        self.assertGreater(new.token[0], old.token[0])

    def test_runtime_writes_require_owned_connection_and_commit_checks_live_session(self):
        with self.assertRaises(core.CaptureSQLError) as error:
            with core.PostgresCaptureJournal(DATABASE, self.factory)._cursor(write=True):
                self.fail('unfenced writer must not acquire cursor')
        self.assertEqual(error.exception.code, 'worker_lock_ausente')
        owner = lease.WorkerLease(DATABASE, self.factory).acquire()
        self.addCleanup(owner.release)
        journal = core.PostgresCaptureJournal(DATABASE, owner.guarded_factory)
        with self.assertRaises(core.CaptureSQLError):
            with journal._cursor(write=True) as cursor:
                cursor.execute("UPDATE operacional.alertad_v2_capture_queue_counters SET pending=100 WHERE lane='recent'")
                owner.db.close()
        with self.factory() as connection:
            self.assertEqual(connection.raw.execute("SELECT pending FROM alertad_v2_capture_queue_counters WHERE lane='recent'").fetchone(), (0,))

    def test_original_runtime_directory_and_publication_threads_use_only_sql_ports(self):
        now = publication.proof.NOW+timedelta(hours=1)
        source = SimulatedLog([Envelope('owned-'+str(n), now,
            '{"kind":"authentication","account_id":"'+publication.proof.SID+'","account_name":"synthetic",'
            '"event_id":4771,"outcome":"failure"}') for n in range(5)])
        with SQLWorker(DATABASE,self.factory,source,clock=lambda:now,free_bytes=lambda:2**40,
            directory_accounts=(publication.proof.SID, publication.proof.SECOND),directory_reader=publication.proof.Reader(),
            directory_poll=.05,publication_poll=.1,retention_budget=.5,source_name='synthetic-owned') as worker:
            deadline=monotonic()+10
            while monotonic()<deadline:
                worker.step()
                with worker.store.journal._cursor() as cursor:
                    cursor.execute('SELECT count(*) FROM operacional.alertad_v2_effects_processed WHERE event_key LIKE %s', ('owned-%',))
                    count=cursor.fetchone()[0]
                if count==5 and worker.publication.ready.is_set() and worker.directory.first_round.is_set():
                    break
                time.sleep(.01)
            self.assertEqual(count,5)
            self.assertIsNone(worker.directory._terminal_error)
            self.assertIsNone(worker.publication._error)
        health=PostgresPublication(DATABASE,self.factory).read(now=now)['health']
        self.assertEqual(health['status'],'stopped')
        self.assertEqual(health['directory']['status'],'stopped')

    def test_native_runtime_harness_through_explicit_serial_sqlite_transport(self):
        with (patch('services.alertad_v2.src.alertad_v2.runtime.write_health',side_effect=AssertionError('no local health')),
              patch('services.alertad_v2.src.alertad_v2.directory_service.write_health',side_effect=AssertionError('no local health')),
              patch('services.alertad_v2.src.alertad_v2.publication.write_health',side_effect=AssertionError('no local projection'))):
            result=runtime_proof.exercise(DATABASE,self.factory,check_contention=False)
        self.assertTrue(result['runtime_original_com_captura_diretorio_publicacao_sql'])
        self.assertFalse(result['takeover_aguarda_transacao_antiga'])

    def test_scope_change_poisons_old_owner_even_if_the_scope_head_is_restored(self):
        owner=lease.WorkerLease(DATABASE,self.factory).acquire()
        self.addCleanup(owner.release)
        with self.factory() as connection:
            connection.raw.execute('INSERT INTO alertad_v2_scope_versions SELECT 2,source_text FROM alertad_v2_scope_versions WHERE revision=1')
            connection.raw.execute('UPDATE alertad_v2_scope_head SET revision=2')
        with self.assertRaises(core.CaptureSQLError) as error:
            owner.assert_active()
        self.assertEqual(error.exception.code,'worker_escopo_alterado')
        with self.factory() as connection:
            connection.raw.execute('UPDATE alertad_v2_scope_head SET revision=1')
        with self.assertRaises(core.CaptureSQLError):
            owner.assert_active()

    def test_incomplete_component_shutdown_keeps_session_exclusion(self):
        source=SimulatedLog()
        worker=SQLWorker(DATABASE,self.factory,source,clock=lambda:publication.proof.NOW,free_bytes=lambda:2**40)
        worker.owner.acquire()
        self.addCleanup(worker.owner.release)
        worker.directory=Mock()
        worker.directory.stop.return_value=False
        with self.assertRaises(core.CaptureSQLError) as error:
            worker.close()
        self.assertEqual(error.exception.code,'worker_encerramento_incompleto')
        self.assertFalse(worker.owner.db.closed)
        with self.assertRaises(core.CaptureSQLError) as error:
            lease.WorkerLease(DATABASE,self.factory).acquire()
        self.assertEqual(error.exception.code,'worker_ja_executando')

    def test_child_failure_marks_runtime_fatal_instead_of_leaving_healthy_heartbeat(self):
        now=publication.proof.NOW+timedelta(hours=1)
        with SQLWorker(DATABASE,self.factory,SimulatedLog(),clock=lambda:now,free_bytes=lambda:2**40,
            directory_accounts=(publication.proof.SID,),directory_reader=publication.proof.Reader(),
            directory_poll=.05,publication_poll=.1,retention_budget=.5) as worker:
            worker.directory._terminal_error='SyntheticFailure'
            with self.assertRaises(core.CaptureSQLError):
                worker.step()
            with worker.store.journal._cursor() as cursor:
                cursor.execute("SELECT payload_text FROM operacional.alertad_v2_component_health WHERE component='runtime'")
                self.assertEqual(json.loads(cursor.fetchone()[0])['status'],'fatal')

    def test_binding_protocol_reproduces_old_preflight_failure_and_accepts_bound_pattern(self):
        with self.factory() as connection:
            with connection.cursor() as cursor:
                with self.assertRaises(ValueError):
                    cursor.execute("SELECT count(*) FROM operacional.alertad_v2_effects_processed WHERE event_key LIKE 'owned-runtime-%'", ())
        self.assertEqual(runtime_proof.count_processed(self.factory),0)

    def test_readonly_resume_refuses_any_worker_generation_even_after_release(self):
        self.assertTrue(runtime_proof.check_prestart(DATABASE,self.factory)['retomada_contexto_inicial_confirmada'])
        with lease.WorkerLease(DATABASE,self.factory):
            with self.assertRaises(core.CaptureSQLError) as error:
                runtime_proof.check_prestart(DATABASE,self.factory)
            self.assertEqual(error.exception.code,'retomada_recusada')
        with self.assertRaises(core.CaptureSQLError):
            runtime_proof.check_prestart(DATABASE,self.factory)


if __name__ == '__main__':
    unittest.main()
