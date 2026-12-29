"""Single-owner AD executor outside capture; own connection, lock and heartbeat."""
from contextlib import closing, ExitStack
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading
import time

from .capture import is_database_busy
from .contracts import CaptureBusy
from .directory_reader import PowerShellDirectoryReader
from .directory_tasks import DirectoryTasks, DirectoryUnavailable
from .instance import instance_lock, InstanceAlreadyRunning
from .runtime import write_health, read_health
from .mailbox import CommandMailbox


class DirectoryService:
    def __init__(self, state_directory, accounts, *, reader=None, clock=None, poll_seconds=1,mailbox_path=None,tasks_factory=DirectoryTasks,storage=None):
        self.root = Path(state_directory)
        self.accounts = tuple(sorted(set(accounts)))
        self._account_set = frozenset(self.accounts)
        if not 1 <= len(self.accounts) <= 10000:
            raise ValueError('bounded directory scope required')
        if not 0 < poll_seconds <= 5:
            raise ValueError('invalid directory poll interval')
        self.reader = reader or PowerShellDirectoryReader()
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.poll_seconds = poll_seconds
        self.mailbox_path=mailbox_path
        self.tasks_factory=tasks_factory
        self.storage=storage
        self.ready, self.first_round, self._stop = threading.Event(), threading.Event(), threading.Event()
        self._thread = None
        self._terminal_error = None
        self._after_account = ''
        self._metrics = {'password_queries': 0, 'lockout_queries': 0, 'query_failures': 0,
                         'database_busy_retries': 0, 'rounds': 0, 'notice_intents': 0,
                         'last_success_utc': None, 'last_error': None}

    def _publish(self, status, **extra):
        body = {'heartbeat_utc': self.clock().isoformat(), 'component': 'directory',
                'status': status, 'selected_accounts': len(self.accounts), 'external_messages': 0,
                **self._metrics, **extra}
        if self.storage is not None:
            self.storage.write_health(body)
        else:
            write_health(self.root/'directory-health.json', body)

    def health(self):
        if self._terminal_error is not None:
            return {'status': 'failed', 'error_type': self._terminal_error, 'alive': False, 'external_messages': 0}
        if self._thread and self._thread.is_alive() and not self.ready.is_set():
            return {'status': 'starting', 'alive': True, 'selected_accounts': len(self.accounts), 'external_messages': 0}
        try:
            result = self.storage.health(now=self.clock(),stale_seconds=30) if self.storage is not None else read_health(self.root/'directory-health.json', now=self.clock(), stale_seconds=30)
            result['alive'] = bool(self._thread and self._thread.is_alive())
            return result
        except (OSError, ValueError, KeyError):
            return {'status': 'health_unavailable', 'alive': bool(self._thread and self._thread.is_alive()), 'external_messages': 0}

    def start(self):
        if self._thread is not None:
            raise RuntimeError('directory service already started')
        self._thread = threading.Thread(target=self._run, name='alertad-v2-directory', daemon=True)
        self._thread.start()

    def stop(self, *, timeout=17):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=timeout)
            return not self._thread.is_alive()
        return True

    def _bridge(self, store):
        # Read at most 100 current lock states, close the effects reader BEFORE
        # writing tasks or waiting on AD. The same events are safe to replay.
        if self.storage is not None:
            rows = self.storage.lock_states(self._after_account)
        else:
            path = self.root/'effects.db'
            with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=0.1)) as connection:
                connection.execute('PRAGMA query_only=ON')
                if connection.execute('PRAGMA application_id').fetchone()[0] != 0x41444532:
                    raise ValueError('unexpected effects database')
                rows = connection.execute('''SELECT account_id,lock_key,lock_at,locked FROM accounts
                    WHERE account_id>? AND lock_key IS NOT NULL ORDER BY account_id LIMIT 100''', (self._after_account,)).fetchall()
        self._after_account = rows[-1][0] if len(rows) == 100 else ''
        for account, key, at, locked in rows:
            if account in self._account_set:
                store.record_lockout(account, key, at=datetime.fromisoformat(at), locked=bool(locked))

    def _observed_reader(self):
        parent = self
        class Reader:
            def _read(self, account, kind):
                parent._metrics[kind+'_queries'] += 1
                parent._publish('querying', query_kind=kind)
                if parent.storage is not None:
                    parent.storage.assert_owner()
                try:
                    method = parent.reader.read_password if kind=='password' else parent.reader.read_lockout
                    result = method(account)
                except DirectoryUnavailable:
                    parent._metrics['query_failures'] += 1
                    parent._metrics['last_error'] = 'directory_unavailable'
                    raise
                parent._metrics['last_success_utc'] = parent.clock().isoformat()
                parent._metrics['last_error'] = None
                return result

            def read_password(self, account):
                return self._read(account, 'password')

            def read_lockout(self, account):
                return self._read(account, 'lockout')
        return Reader()

    def _run(self):
        try:
            with ExitStack() as resources:
                if self.storage is not None:
                    store,mailbox=resources.enter_context(self.storage.open())
                else:
                    resources.enter_context(instance_lock(self.root/'directory.instance.lock'))
                    store=resources.enter_context(self.tasks_factory(self.root/'directory.db'))
                    mailbox=resources.enter_context(CommandMailbox(self.mailbox_path,create=True)) if self.mailbox_path else None
                store.sync_accounts(self.accounts)
                store.recover_interrupted()
                reader = self._observed_reader()
                self._publish('starting')
                self.ready.set()
                while not self._stop.is_set():
                    try:
                        now = self.clock()
                        self._bridge(store)
                        store.plan_day(now=now)
                        if mailbox:
                            mailbox.touch(self.accounts,now=now)
                            mailbox.consume(store,now=now)
                        store.run_due(reader, now=now, limit=1, clock=self.clock)
                        if mailbox:
                            mailbox.consume(store,now=self.clock())
                        store.plan_notices(now=self.clock())
                        # This scoped pilot has a tiny intent table. Only the
                        # component's own DB is read, never the raw event journal.
                        self._metrics['notice_intents'] = self.storage.notice_count() if self.storage is not None else store._one('SELECT COUNT(*) FROM notices')[0]
                        self._metrics['rounds'] += 1
                        self._publish('degraded' if self._metrics['last_error'] else 'running')
                    except (sqlite3.OperationalError, CaptureBusy) as exc:
                        if not is_database_busy(exc):
                            raise
                        self._metrics['database_busy_retries'] += 1
                        self._publish('database_busy')
                    self.first_round.set()
                    self._stop.wait(self.poll_seconds)
                self._publish('stopped')
                if mailbox:
                    with mailbox._transaction():
                        mailbox._connection.execute('DELETE FROM worker')
        except Exception as exc:
            self._terminal_error = type(exc).__name__
            try:
                if not isinstance(exc, InstanceAlreadyRunning):
                    self._publish('failed', error_type=type(exc).__name__)
            except Exception:
                pass
            self.ready.set()
