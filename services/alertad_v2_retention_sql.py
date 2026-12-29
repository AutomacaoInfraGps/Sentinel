"""Bounded, resumable retention of V2 payload/details, dedicated SQL isolate only."""
from datetime import datetime, timedelta
from time import monotonic

from services.alertad_v2_capture_sql import CaptureSQLBusy, CaptureSQLError, EFFECTS_LOCK_SQL, marks, table
from services.alertad_v2.src.alertad_v2.detection import stamp
from services.alertad_v2.src.alertad_v2.retention import MINIMUM_RESERVE, PRUNED_PAYLOAD, RetentionPolicy


PROGRESS = 'operacional.alertad_v2_retention_progress'
DETAILS = 'operacional.alertad_v2_effects_event_details'
FIELDS = ('raw_cursor', 'raw_upper', 'details_cursor', 'details_upper', 'raw_cutoff', 'details_cutoff',
          'raw_done', 'details_done', 'raw_total', 'details_total', 'next_sweep',
          'raw_days', 'authentication_days', 'last_success_utc')


class PostgresRetentionManager:
    def __init__(self, journal, *, policy=None, batch_size=250, clock=monotonic, budget_seconds=.05):
        if type(batch_size) is not int or not 1 <= batch_size <= 500:
            raise ValueError('retention batch must be 1..500')
        if isinstance(budget_seconds, bool) or not isinstance(budget_seconds, (int, float)) or not .001 <= budget_seconds <= 1:
            raise ValueError('invalid retention budget')
        self.journal, self.policy = journal, policy or RetentionPolicy()
        self.batch_size, self.clock, self.budget = batch_size, clock, budget_seconds
        self.next_run = None
        self._health = {'status': 'starting'}

    def _load(self, cursor):
        cursor.execute('SELECT version,' + ','.join(FIELDS) + ' FROM ' + PROGRESS + ' WHERE id=1')
        row = cursor.fetchone()
        if row is None:
            return None
        if row[0] != 1:
            raise CaptureSQLError('retencao_divergente')
        return dict(zip(FIELDS, row[1:]))

    def _new_sweep(self, cursor, now, previous):
        cursor.execute('SELECT COALESCE(MAX(ingress_id),0) FROM ' + table('capture_events'))
        raw_upper = max(0, cursor.fetchone()[0])
        cursor.execute('SELECT COALESCE(MAX(source_order),0) FROM ' + DETAILS)
        details_upper = max(0, cursor.fetchone()[0])
        return dict(raw_cursor=0, raw_upper=raw_upper, details_cursor=0, details_upper=details_upper,
                    raw_cutoff=stamp(now - timedelta(days=self.policy.raw_days)),
                    details_cutoff=stamp(now - timedelta(days=self.policy.authentication_days)),
                    raw_done=0, details_done=0, raw_total=previous['raw_total'] if previous else 0,
                    details_total=previous['details_total'] if previous else 0, next_sweep=None,
                    raw_days=self.policy.raw_days, authentication_days=self.policy.authentication_days,
                    last_success_utc=previous['last_success_utc'] if previous else None)

    def _save(self, cursor, progress):
        assignments = ','.join(name + '=EXCLUDED.' + name for name in FIELDS)
        cursor.execute('INSERT INTO ' + PROGRESS + ' (id,version,' + ','.join(FIELDS) + ') VALUES (1,1,' +
                       marks(FIELDS) + ') ON CONFLICT(id) DO UPDATE SET ' + assignments,
                       tuple(progress[name] for name in FIELDS))

    def _raw_batch(self, cursor, progress):
        cursor.execute('SELECT ingress_id,occurred_at_utc FROM ' + table('capture_events') +
                       ' WHERE ingress_id>%s AND ingress_id<=%s ORDER BY ingress_id LIMIT %s',
                       (progress['raw_cursor'], progress['raw_upper'], self.batch_size))
        rows = cursor.fetchall()
        cutoff = datetime.fromisoformat(progress['raw_cutoff'])
        eligible = [row[0] for row in rows if datetime.fromisoformat(row[1]) < cutoff]
        if eligible:
            cursor.execute('UPDATE ' + table('capture_events') + ' AS e SET payload_json=%s WHERE e.ingress_id IN (' +
                           marks(eligible) + ') AND e.payload_json<>%s AND EXISTS(SELECT 1 FROM ' + table('work_items') +
                           ' w WHERE w.event_key=e.event_key AND w.done=1)',
                           (PRUNED_PAYLOAD, *eligible, PRUNED_PAYLOAD))
            progress['raw_total'] += cursor.rowcount
        if rows:
            progress['raw_cursor'] = rows[-1][0]
        progress['raw_done'] = int(len(rows) < self.batch_size)

    def _details_batch(self, cursor, progress):
        cursor.execute('SELECT source_order,kind,occurred_at FROM ' + DETAILS +
                       ' WHERE source_order>%s AND source_order<=%s ORDER BY source_order LIMIT %s',
                       (progress['details_cursor'], progress['details_upper'], self.batch_size))
        rows = cursor.fetchall()
        cutoff = datetime.fromisoformat(progress['details_cutoff'])
        eligible = [row[0] for row in rows if row[1] == 'authentication' and datetime.fromisoformat(row[2]) < cutoff]
        if eligible:
            cursor.execute('DELETE FROM ' + DETAILS + ' WHERE source_order IN (' + marks(eligible) +
                           ") AND kind='authentication'", tuple(eligible))
            progress['details_total'] += cursor.rowcount
        if rows:
            progress['details_cursor'] = rows[-1][0]
        progress['details_done'] = int(len(rows) < self.batch_size)

    def health(self):
        return dict(self._health, batch_size=self.batch_size)

    def step(self, *, now, free_bytes, force=False):
        stamp(now)
        if not force and self.next_run is not None and now < self.next_run:
            return self.health()
        self.next_run = now + timedelta(seconds=1)
        if free_bytes < MINIMUM_RESERVE:
            self._health = {'status': 'insufficient_reserve'}
            return self.health()
        try:
            with self.journal._cursor(write=True, budget_ms=int(self.budget * 1000), lock_ms=1) as cursor:
                # All cross-store writers acquire capture before effects. Effects
                # processing releases its own transaction before capture ack.
                cursor.execute(EFFECTS_LOCK_SQL)
                started = self.clock()
                progress = self._load(cursor)
                complete = progress is not None and progress['raw_done'] and progress['details_done']
                if complete and not force and now < datetime.fromisoformat(progress['next_sweep']):
                    self._health = dict(progress, status='sweep_complete')
                    return self.health()
                if progress is None or complete:
                    progress = self._new_sweep(cursor, now, progress)
                if not progress['raw_done']:
                    self._raw_batch(cursor, progress)
                if not progress['details_done']:
                    self._details_batch(cursor, progress)
                complete = progress['raw_done'] and progress['details_done']
                if complete:
                    progress['next_sweep'] = stamp(now + timedelta(hours=1))
                progress['last_success_utc'] = stamp(now)
                self._save(cursor, progress)
                if self.clock() - started > self.budget:
                    raise CaptureSQLBusy('orcamento')
            self._health = dict(progress, status='sweep_complete' if complete else 'running')
        except CaptureSQLBusy as error:
            if error.code == 'orcamento':
                self.batch_size = max(1, self.batch_size // 2)
            self._health = {'status': 'time_budget' if error.code == 'orcamento' else 'database_busy'}
        except CaptureSQLError as error:
            if error.code.startswith('worker_'):
                raise
            self._health = {'status': 'confirmation_pending' if error.code == 'commit_incerto' else 'failed', 'code': error.code}
        except Exception:
            self._health = {'status': 'failed'}
        return self.health()
