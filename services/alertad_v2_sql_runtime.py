"""Compose the original V2 runtime with SQL ports, dedicated synthetic isolate.

Callers must explicitly supply their source, AD adapter, clock and disk probe.
No launcher, real source, sender, production selector or implicit file fallback.
"""
from contextlib import contextmanager, ExitStack

from services.alertad_v2_capture_sql import CaptureSQLError, PostgresCaptureJournal
from services.alertad_v2_effects_sql import PostgresIntegratedEffects
from services.alertad_v2_directory_sql import PostgresDirectoryTasks, PostgresCommandMailbox
from services.alertad_v2_publication_sql import PostgresPublication, PREFIX
from services.alertad_v2_recovery_sql import PostgresRecoveryPersistence
from services.alertad_v2_retention_sql import PostgresRetentionManager
from services.alertad_v2_worker_lease import WorkerLease
from services.alertad_v2.src.alertad_v2.runtime import Runtime, health_view
from services.alertad_v2.src.alertad_v2.recovery import RecoveryController
from services.alertad_v2.src.alertad_v2.directory_service import DirectoryService
from services.alertad_v2.src.alertad_v2.publication import PublicationService


class HealthPort:
    def __init__(self, store, lease, component):
        self.store, self.lease, self.component = store, lease, component

    def write_health(self, body):
        with self.store.journal._cursor() as cursor:
            cursor.execute('SELECT revision FROM '+PREFIX+'component_health WHERE component=%s', (self.component,))
            row = cursor.fetchone()
        return self.store.put_health(self.component, body, expected_revision=row[0] if row else 0)

    def health(self, *, now, stale_seconds=90):
        with self.store.journal._cursor() as cursor:
            cursor.execute('SELECT payload_text FROM '+PREFIX+'component_health WHERE component=%s', (self.component,))
            row = cursor.fetchone()
        if row is None:
            return {'status': 'starting'}
        import json
        return health_view(json.loads(row[0]), now=now, stale_seconds=stale_seconds)


class RuntimePort(HealthPort):
    def __init__(self, store, lease, journal, free_bytes, retention_budget):
        super().__init__(store, lease, 'runtime')
        self.retention = PostgresRetentionManager(journal, budget_seconds=retention_budget)
        self.free_bytes = free_bytes


class DirectoryPort(HealthPort):
    def __init__(self, store, lease):
        super().__init__(store, lease, 'directory')

    @contextmanager
    def open(self):
        with self.lease.component('directory'), ExitStack() as resources:
            tasks = resources.enter_context(PostgresDirectoryTasks(self.lease.database, self.lease.guarded_factory))
            mailbox = resources.enter_context(PostgresCommandMailbox(self.lease.database, self.lease.guarded_factory))
            yield tasks, mailbox

    def assert_owner(self):
        self.lease.assert_active()

    def lock_states(self, after):
        with self.store.journal._cursor() as cursor:
            cursor.execute('SELECT account_id,lock_key,lock_at,locked FROM '+PREFIX+'effects_accounts '
                'WHERE account_id>%s AND lock_key IS NOT NULL ORDER BY account_id LIMIT 100', (after,))
            return cursor.fetchall()

    def notice_count(self):
        with self.store.journal._cursor() as cursor:
            cursor.execute('SELECT COUNT(*) FROM '+PREFIX+'directory_notices')
            return cursor.fetchone()[0]


class PublicationPort(HealthPort):
    def __init__(self, store, lease):
        super().__init__(store, lease, 'publication')

    def open(self):
        return self.lease.component('publication')

    def publish(self, *, now):
        return self.store.publish(now=now)


class OwnedSource:
    def __init__(self, source, lease):
        self.source, self.lease = source, lease

    def snapshot(self):
        self.lease.assert_active()
        return self.source.snapshot()

    def open_range(self, **kwargs):
        self.lease.assert_active()
        source_range, lease = self.source.open_range(**kwargs), self.lease
        class Range:
            def read_after(self, *args, **options):
                lease.assert_active()
                return source_range.read_after(*args, **options)
        return Range()

    def health(self):
        self.lease.assert_active()
        reader = getattr(self.source, 'health', None)
        return reader() if reader else {'status': 'simulated'}


class SQLWorker:
    def __init__(self, database, factory, source, *, clock, free_bytes,
                 directory_accounts=(), directory_reader=None, recover=True,
                 source_name='local-forwarded-events', directory_poll=1, publication_poll=5,
                 retention_budget=.05):
        if not callable(clock) or not callable(free_bytes) or type(recover) is not bool:
            raise ValueError('explicit runtime context required')
        self.owner = WorkerLease(database, factory)
        self.clock, self.disk, self.source = clock, free_bytes, source
        self.selected = tuple(sorted(set(directory_accounts)))
        if self.selected and directory_reader is None:
            raise ValueError('explicit directory adapter required')
        self.reader, self.recover, self.source_name = directory_reader, recover, source_name
        self.directory_poll, self.publication_poll = directory_poll, publication_poll
        self.retention_budget = retention_budget
        self.runtime = self.effects = self.directory = self.publication = None
        self.resources = None
        self.failed = self.running = False

    def start(self):
        if self.resources is not None:
            raise CaptureSQLError('worker_contexto_divergente')
        self.resources = ExitStack()
        try:
            self.resources.enter_context(self.owner)
            self.resources.enter_context(self.owner.component('runtime'))
            self.store = PostgresPublication(self.owner.database, self.owner.guarded_factory)
            with self.store.source() as source:
                scope = source.scope
                if source.scope_revision != self.owner.token[2] or not set(self.selected) <= set(scope.accounts):
                    raise CaptureSQLError('worker_escopo_alterado')
            journal = PostgresCaptureJournal(self.owner.database, self.owner.guarded_factory)
            self.effects = self.resources.enter_context(PostgresIntegratedEffects(self.owner.database, self.owner.guarded_factory, scope=scope))
            self.effects.set_access_exceptions(('Fortinet',))
            controller = RecoveryController(journal, OwnedSource(self.source, self.owner), source_name=self.source_name,
                                            persistence=PostgresRecoveryPersistence(journal))
            self.directory = DirectoryService('unused-sql-source', self.selected, reader=self.reader, clock=self.clock,
                poll_seconds=self.directory_poll, storage=DirectoryPort(self.store, self.owner)) if self.selected else None
            self.publication = PublicationService('unused-sql-source', scope, clock=self.clock,
                poll_seconds=self.publication_poll, storage=PublicationPort(self.store, self.owner))
            persistence = RuntimePort(self.store, self.owner, journal, self.disk, self.retention_budget)
            self.runtime = Runtime(controller, self.effects, None, recover=self.recover, clock=self.clock,
                directory=self.directory, publication=self.publication, persistence=persistence)
            self.runtime.start(now=self.clock())
            self.running = True
            if self.directory:
                self.directory.start()
            self.publication.start()
            return self
        except BaseException:
            self.failed = True
            self.close()
            raise

    def step(self):
        if not self.running:
            raise CaptureSQLError('worker_nao_iniciado')
        try:
            self.owner.assert_active()
            if (self.directory is not None and self.directory._terminal_error) or self.publication._error:
                raise CaptureSQLError('worker_componente_falhou')
            return self.runtime.step(now=self.clock())
        except BaseException as error:
            self.failed = True
            if isinstance(error, Exception) and not self.owner.poisoned and self.runtime._health.get('status') != 'fatal':
                try:
                    self.runtime._publish('fatal', self.clock(), error_type=type(error).__name__)
                except Exception:
                    pass  # SQL/ownership failure cannot be repaired through local health.
            raise

    def close(self):
        # A stuck component retains session ownership; do not permit overlap.
        if self.directory and not self.directory.stop():
            self.owner.poisoned = True
            raise CaptureSQLError('worker_encerramento_incompleto')
        healthy = self.running and not self.failed and not self.owner.poisoned
        if healthy:
            self.runtime.stop(now=self.clock())
        if self.publication and not self.publication.stop():
            self.owner.poisoned = True
            raise CaptureSQLError('worker_encerramento_incompleto')
        if healthy:
            self.runtime.stop(now=self.clock())
        self.running = False
        if self.resources is not None:
            self.resources.close()

    def __enter__(self):
        return self.start()

    def __exit__(self, kind, value, trace):
        self.failed = self.failed or kind is not None
        self.close()
