"""Session exclusion plus transaction fencing for explicitly isolated V1 workers."""
from contextlib import contextmanager
import threading

from services.alertad_v1_sql_core import IsolatedV1Core, CoreError
from services.alertad_v1.src.alertad.worker import WorkerAlreadyRunningError
from services.alertad_v1.src.alertad import manual_refresh

LOCK_NAMESPACE = 0x415631
LOCK_RESOURCE = 7
LOCK_EXISTS = '''SELECT EXISTS(SELECT 1 FROM pg_catalog.pg_locks
    WHERE locktype='advisory' AND pid=%s AND classid=%s::oid AND objid=%s::oid
      AND objsubid=2 AND granted
      AND database=(SELECT oid FROM pg_catalog.pg_database WHERE datname=current_database()))'''


class WorkerLease:
    def __init__(self, store):
        self.store = store
        self.db = None
        self.token = None
        self.poisoned = False
        self.acquired = False

    def acquire(self):
        with self.store._guard_mutex:
            if self.store._lease is not None:
                raise WorkerAlreadyRunningError('Worker SQL ja possui contexto ativo.')
            self.store._lease = self
        try:
            self.db = self.store.factory(read_only=False)
            if self.db.autocommit is not False:
                raise CoreError('transacao_ausente')
            with self.db.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout='3s'")
                cursor.execute("SET LOCAL statement_timeout='10s'")
                cursor.execute('SELECT current_database(),current_user,inet_server_port()')
                if cursor.fetchone() != (self.store.database,'sentinel_collector',5433):
                    raise CoreError('identidade_divergente')
                cursor.execute('SELECT pg_try_advisory_lock(%s::integer,%s::integer)',(LOCK_NAMESPACE,LOCK_RESOURCE))
                if cursor.fetchone() != (True,):
                    raise WorkerAlreadyRunningError('Outro worker SQL possui o estado.')
                self.acquired = True
                cursor.execute('UPDATE operacional.alertad_v1_worker_fence SET epoch=epoch+1,owner_pid=pg_backend_pid() '
                               'WHERE id=1 AND epoch<9223372036854775807 RETURNING epoch,owner_pid')
                self.token = cursor.fetchone()
                if self.token is None:
                    raise CoreError('controle_nao_inicializado')
            self.db.commit()
        except BaseException:
            try:
                self.release()
            except Exception:
                pass
            raise
        return self

    def validate(self, db, *, writable):
        if self.poisoned or self.db is None or self.db.closed or self.token is None:
            self.poisoned = True
            raise CoreError('worker_lock_perdido')
        with db.cursor() as cursor:
            cursor.execute('SELECT epoch,owner_pid FROM operacional.alertad_v1_worker_fence WHERE id=1'
                           + (' FOR SHARE' if writable else ''))
            if cursor.fetchone() != self.token:
                self.poisoned = True
                raise CoreError('worker_lock_perdido')
            cursor.execute(LOCK_EXISTS,(self.token[1],LOCK_NAMESPACE,LOCK_RESOURCE))
            if cursor.fetchone() != (True,):
                self.poisoned = True
                raise CoreError('worker_lock_perdido')

    def release(self):
        try:
            if self.db is not None and not self.db.closed:
                try:
                    self.db.rollback()
                    with self.db.cursor() as cursor:
                        if self.token is not None:
                            cursor.execute('UPDATE operacional.alertad_v1_worker_fence SET owner_pid=NULL '
                                           'WHERE id=1 AND epoch=%s AND owner_pid=%s',self.token)
                        if self.acquired:
                            cursor.execute('SELECT pg_advisory_unlock(%s::integer,%s::integer)',(LOCK_NAMESPACE,LOCK_RESOURCE))
                    self.db.commit()
                finally:
                    self.db.close()
        finally:
            self.poisoned = True
            self.acquired = False
            with self.store._guard_mutex:
                if self.store._lease is self:
                    self.store._lease = None

    def __enter__(self): return self.acquire()
    def __exit__(self,exc_type,exc,tb):
        try:
            self.release()
        except Exception:
            if exc_type is None:
                raise


class IsolatedWorkerStore(IsolatedV1Core):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self._lease = None
        self._guard_mutex = threading.Lock()

    def worker_lock(self):
        return WorkerLease(self)

    @contextmanager
    def _connection(self,*,immediate=False):
        lease = self._lease
        if lease is None:
            raise CoreError('worker_lock_ausente')
        with super()._connection(immediate=immediate) as connection:
            lease.validate(connection.db,writable=immediate)
            yield connection
            lease.validate(connection.db,writable=immediate)

    def assert_worker_lock(self):
        with self._connection():
            pass


def refresh(store, *, request_id=None, now=None):
    def factory(*,writable):
        return store._connection(immediate=writable)
    if request_id is not None:
        return manual_refresh.refresh_status(None,request_id,now=now,connection_factory=factory)
    return manual_refresh.request_refresh(None,now=now,connection_factory=factory)
