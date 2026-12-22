"""Bounded retention of payload/detail data; identities and business effects survive."""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime,timedelta
import sqlite3
import time

from .capture import is_database_busy
from .detection import stamp


PRUNED_PAYLOAD='{"kind":"ignored","retention_pruned":true}'
MINIMUM_RESERVE=128*1024**2


@dataclass(frozen=True)
class RetentionPolicy:
    raw_days:int=2
    authentication_days:int=7

    def __post_init__(self):
        if any(type(value) is not int or not 1<=value<=365 for value in
               (self.raw_days,self.authentication_days)) or self.authentication_days<self.raw_days:
            raise ValueError('retention requires 1..365 days and details >= raw')


@contextmanager
def sql_budget(connection,seconds=.05):
    deadline=time.monotonic()+seconds
    connection.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
    try:
        yield
    finally:
        connection.set_progress_handler(None,0)


class RetentionManager:
    """Same owner/thread as the stores. At most two small transactions per step.

    Done capture rows keep their key, digest and receipt membership. Only their
    payload becomes an explicit retention marker. Processed identities, queues,
    checkpoints, alerts/outbox, directory notices, lockouts and aggregates are
    never deleted. SQLite freed pages are reused; no VACUUM is run here.
    """
    def __init__(self,journal,effects,*,policy=None,batch_size=250):
        if type(batch_size) is not int or not 1<=batch_size<=500:
            raise ValueError('retention batch must be 1..500')
        self.journal,self.effects=journal,effects
        self.policy=policy or RetentionPolicy()
        self.batch_size=batch_size
        self.has_details=effects._one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='event_details'") is not None
        self._next_run=None
        self._next_sweep=None
        self._complete=False
        self._started=False
        self.raw_cursor=self.details_cursor=0
        self.raw_total=self.details_total=0
        self.busy_retries=0
        self._health={'status':'starting'}

    def health(self):
        return dict(self._health,raw_days=self.policy.raw_days,
                    authentication_days=self.policy.authentication_days,
                    raw_payloads_pruned=self.raw_total,
                    authentication_details_deleted=self.details_total,
                    batch_size=self.batch_size,
                    database_busy_retries=self.busy_retries)

    def _capture_batch(self):
        with sql_budget(self.journal._connection),self.journal._transaction():
            rows=self.journal._connection.execute('''SELECT ingress_id,occurred_at_utc
                FROM capture_events WHERE ingress_id>? AND ingress_id<=?
                ORDER BY ingress_id LIMIT ?''',(self.raw_cursor,self.raw_upper,self.batch_size)).fetchall()
            eligible=[row['ingress_id'] for row in rows
                      if datetime.fromisoformat(row['occurred_at_utc'])<self._raw_cutoff]
            changed=self.journal._connection.executemany('''UPDATE capture_events SET payload_json=?
                WHERE ingress_id=? AND payload_json<>? AND EXISTS(
                    SELECT 1 FROM work_items w WHERE w.event_key=capture_events.event_key AND w.done=1)''',
                ((PRUNED_PAYLOAD,key,PRUNED_PAYLOAD) for key in eligible)).rowcount if eligible else 0
        if rows:
            self.raw_cursor=rows[-1]['ingress_id']
        self.raw_total+=changed
        self.raw_done=len(rows)<self.batch_size

    def _details_batch(self):
        with sql_budget(self.effects._connection),self.effects._transaction():
            rows=self.effects._connection.execute('''SELECT rowid AS position,kind,occurred_at
                FROM event_details WHERE rowid>? AND rowid<=? ORDER BY rowid LIMIT ?''',
                (self.details_cursor,self.details_upper,self.batch_size)).fetchall()
            eligible=[row['position'] for row in rows if row['kind']=='authentication'
                      and datetime.fromisoformat(row['occurred_at'])<self._details_cutoff]
            changed=self.effects._connection.executemany('DELETE FROM event_details WHERE rowid=?',
                ((key,) for key in eligible)).rowcount if eligible else 0
        if rows:
            self.details_cursor=rows[-1]['position']
        self.details_total+=changed
        self.details_done=len(rows)<self.batch_size

    def step(self,*,now,free_bytes,force=False):
        stamp(now)
        if not force and self._next_run and now<self._next_run:
            return self.health()
        self._next_run=now+timedelta(seconds=1)
        if free_bytes<MINIMUM_RESERVE:
            self._health={'status':'insufficient_reserve'}
            return self.health()
        if self._complete and not force and now<self._next_sweep:
            return self.health()
        try:
            if not self._started or self._complete:
                self.raw_upper=self.journal._one('SELECT COALESCE(MAX(ingress_id),0) FROM capture_events')[0]
                self.details_upper=self.effects._one('SELECT COALESCE(MAX(rowid),0) FROM event_details')[0] if self.has_details else 0
                self.raw_cursor=self.details_cursor=0
                self.raw_done=False
                self.details_done=not self.has_details
                self._raw_cutoff=now-timedelta(days=self.policy.raw_days)
                self._details_cutoff=now-timedelta(days=self.policy.authentication_days)
                self._started=True
                self._complete=False
            if not self.raw_done:
                self._capture_batch()
            if not self.details_done:
                self._details_batch()
            self._complete=self.raw_done and self.details_done
            if self._complete:
                self._next_sweep=now+timedelta(hours=1)
            self._health={'status':'sweep_complete' if self._complete else 'running',
                          'last_success_utc':stamp(now)}
        except sqlite3.OperationalError as exc:
            if is_database_busy(exc):
                self.busy_retries+=1
                status='database_busy'
            elif getattr(exc,'sqlite_errorcode',None)==sqlite3.SQLITE_INTERRUPT:
                self.batch_size=max(1,self.batch_size//2)
                status='time_budget'
            else:
                status='failed'
            self._health={'status':status,'error_type':type(exc).__name__}
        except Exception as exc:
            self._health={'status':'failed','error_type':type(exc).__name__}
        return self.health()
