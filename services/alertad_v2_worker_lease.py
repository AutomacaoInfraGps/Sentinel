"""Session exclusion and generation fencing for the synthetic V2 SQL worker."""
from contextlib import contextmanager
import re
import threading

from services.alertad_v2_capture_sql import CaptureSQLError

DATABASE = re.compile(r'sentinel_alertad_v2_(?:runtime|web)_[0-9]{8}_[0-9]{6}_[0-9]{3}')
NAMESPACE, RESOURCE = 0x415632, 7
FENCE = 'operacional.alertad_v2_worker_fence'
HELD = """SELECT EXISTS(SELECT 1 FROM pg_catalog.pg_locks
    WHERE locktype='advisory' AND pid=%s AND classid=%s::oid AND objid=%s::oid
      AND objsubid=2 AND granted
      AND database=(SELECT oid FROM pg_catalog.pg_database WHERE datname=current_database()))"""


class WorkerLease:
    def __init__(self, database, factory):
        if not isinstance(database, str) or DATABASE.fullmatch(database) is None:
            raise CaptureSQLError('destino_divergente')
        self.database, self.factory = database, factory
        self.db, self.token = None, None
        self.acquired, self.poisoned = False, False
        self._mutex = threading.Lock()
        self._components = set()

    def acquire(self):
        if self.db is not None or self.poisoned:
            raise CaptureSQLError('worker_contexto_divergente')
        try:
            self.db = self.factory()
            if self.db.autocommit is not False:
                raise CaptureSQLError('transacao_ausente')
            with self.db.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout='3s'")
                cursor.execute("SET LOCAL statement_timeout='5s'")
                cursor.execute('SELECT current_database(),current_user,inet_server_port()')
                if cursor.fetchone() != (self.database, 'sentinel_collector', 5433):
                    raise CaptureSQLError('destino_divergente')
                cursor.execute('SELECT pg_try_advisory_lock(%s::integer,%s::integer)', (NAMESPACE, RESOURCE))
                if cursor.fetchone() != (True,):
                    raise CaptureSQLError('worker_ja_executando')
                self.acquired = True
                cursor.execute('UPDATE '+FENCE+' SET epoch=epoch+1,owner_pid=pg_backend_pid(),'
                    'scope_revision=(SELECT revision FROM operacional.alertad_v2_scope_head WHERE singleton=1) '
                    'WHERE id=1 AND version=1 AND epoch<9223372036854775807 RETURNING epoch,owner_pid,scope_revision')
                self.token = cursor.fetchone()
                if self.token is None or self.token[2] is None:
                    raise CaptureSQLError('worker_controle_nao_inicializado')
            self.db.commit()
            return self
        except BaseException as error:
            try:
                self.release()
            except Exception:
                pass
            if isinstance(error, (CaptureSQLError, KeyboardInterrupt, SystemExit)):
                raise
            raise CaptureSQLError('worker_admissao_nao_confirmada', sqlstate=getattr(error, 'sqlstate', None)) from None

    def validate(self, cursor, *, writable=False):
        if self.poisoned or self.db is None or self.db.closed or self.token is None:
            self.poisoned = True
            raise CaptureSQLError('worker_lock_perdido')
        cursor.execute('SELECT current_database(),current_user,inet_server_port()')
        if cursor.fetchone() != (self.database, 'sentinel_collector', 5433):
            self.poisoned = True
            raise CaptureSQLError('destino_divergente')
        cursor.execute('SELECT epoch,owner_pid,scope_revision FROM '+FENCE+' WHERE id=1' + (' FOR SHARE' if writable else ''))
        if cursor.fetchone() != self.token:
            self.poisoned = True
            raise CaptureSQLError('worker_lock_perdido')
        cursor.execute(HELD, (self.token[1], NAMESPACE, RESOURCE))
        if cursor.fetchone() != (True,):
            self.poisoned = True
            raise CaptureSQLError('worker_lock_perdido')
        cursor.execute('SELECT revision FROM operacional.alertad_v2_scope_head WHERE singleton=1' + (' FOR SHARE' if writable else ''))
        if cursor.fetchone() != (self.token[2],):
            self.poisoned = True
            raise CaptureSQLError('worker_escopo_alterado')

    def assert_active(self):
        try:
            with self.factory() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL statement_timeout='5s'")
                    self.validate(cursor)
        except CaptureSQLError:
            raise
        except Exception as error:
            self.poisoned = True
            raise CaptureSQLError('worker_verificacao_nao_confirmada', sqlstate=getattr(error, 'sqlstate', None)) from None

    @contextmanager
    def guarded_factory(self):
        with self.factory() as connection:
            guard = GuardedConnection(connection, self)
            yield guard
            # Validate on the transaction connection before its real commit.
            # FOR SHARE keeps takeover behind any in-flight write transaction.
            if guard.started:
                with connection.cursor() as cursor:
                    self.validate(cursor, writable=guard.writable)

    @contextmanager
    def component(self, name):
        self.assert_active()
        with self._mutex:
            if name in self._components:
                raise CaptureSQLError('worker_componente_duplicado')
            self._components.add(name)
        try:
            yield
        finally:
            with self._mutex:
                self._components.discard(name)

    def release(self):
        try:
            if self.db is not None and not self.db.closed:
                try:
                    self.db.rollback()
                    with self.db.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout='3s'")
                        cursor.execute("SET LOCAL statement_timeout='5s'")
                        if self.token is not None:
                            cursor.execute('UPDATE '+FENCE+' SET owner_pid=NULL WHERE id=1 AND epoch=%s AND owner_pid=%s AND scope_revision=%s', self.token)
                        if self.acquired:
                            cursor.execute('SELECT pg_advisory_unlock(%s::integer,%s::integer)', (NAMESPACE, RESOURCE))
                    self.db.commit()
                finally:
                    self.db.close()
        finally:
            self.poisoned = True
            self.acquired = False

    def __enter__(self):
        return self.acquire()

    def __exit__(self, kind, value, trace):
        try:
            self.release()
        except Exception:
            if kind is None:
                raise CaptureSQLError('worker_encerramento_nao_confirmado') from None


class GuardedConnection:
    worker_fenced = True

    def __init__(self, raw, lease):
        self.raw, self.lease = raw, lease
        self.started, self.writable = False, False

    @contextmanager
    def cursor(self):
        with self.raw.cursor() as cursor:
            yield GuardedCursor(cursor, self)


class GuardedCursor:
    def __init__(self, raw, connection):
        self.raw, self.connection = raw, connection

    def execute(self, sql, params=()):
        connection = self.connection
        if connection.lease.poisoned or connection.lease.db is None or connection.lease.db.closed:
            raise CaptureSQLError('worker_lock_perdido')
        if sql.startswith('SET TRANSACTION '):
            connection.writable = 'READ ONLY' not in sql
        elif not sql.startswith('SET ') and not connection.started:
            connection.lease.validate(self.raw, writable=connection.writable)
            connection.started = True
        return self.raw.execute(sql, params)

    def __getattr__(self, name):
        return getattr(self.raw, name)

    def __iter__(self):
        return iter(self.raw)
