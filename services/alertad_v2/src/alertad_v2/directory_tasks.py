"""Durable AD task policy, tested with fake readers. No network or send client."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
from uuid import uuid4

from .contracts import nonempty
from .database import LocalDatabase, ForeignDatabase
from .detection import stamp


BRASILIA = timezone(timedelta(hours=-3))
EXPIRED_NOTICE_AFTER_DAYS = 7


def day_at(now):
    stamp(now)
    return now.astimezone(BRASILIA).date().isoformat()


def identity(*values):
    return hashlib.sha256(json.dumps(values, separators=(',', ':'), sort_keys=True).encode()).hexdigest()


class DirectoryUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class PasswordFacts:
    expires_at: datetime | None
    last_set: datetime | None
    never_expires: bool = False
    must_change: bool = False

    def __post_init__(self):
        if type(self.never_expires) is not bool or type(self.must_change) is not bool:
            raise ValueError('invalid password flags')
        for value in (self.expires_at, self.last_set):
            if value is not None:
                stamp(value)
        if self.expires_at is None and not (self.never_expires or self.must_change):
            raise ValueError('directory expiry evidence required')


@dataclass(frozen=True)
class LockoutFacts:
    locked: bool

    def __post_init__(self):
        if type(self.locked) is not bool:
            raise ValueError('explicit lockout boolean required')


class DirectoryTasks(LocalDatabase):
    application_id = 0x41445432
    schema_version=1

    def _initialize(self):
        statements = (
            'CREATE TABLE scope(account TEXT PRIMARY KEY,enabled INTEGER NOT NULL)',
            'CREATE TABLE passwords(account TEXT PRIMARY KEY,state_json TEXT NOT NULL)',
            '''CREATE TABLE jobs(job_id TEXT PRIMARY KEY,account TEXT NOT NULL,kind TEXT NOT NULL,
                day TEXT,request_id TEXT,revision TEXT,step INTEGER NOT NULL,due TEXT NOT NULL,
                status TEXT NOT NULL,token TEXT)''',
            'CREATE INDEX idx_jobs_due ON jobs(status,due)',
            'CREATE TABLE requests(request_id TEXT PRIMARY KEY,digest TEXT NOT NULL)',
            'CREATE TABLE lockouts(account TEXT PRIMARY KEY,revision TEXT NOT NULL,at TEXT NOT NULL,locked INTEGER NOT NULL,checked_at TEXT,error TEXT)',
            'CREATE TABLE lock_events(event_key TEXT PRIMARY KEY,digest TEXT NOT NULL)',
            'CREATE TABLE email_cycles(cycle TEXT PRIMARY KEY)',
            '''CREATE TABLE notices(notice_id TEXT PRIMARY KEY,account TEXT NOT NULL,kind TEXT NOT NULL,
                channel TEXT NOT NULL CHECK(channel IN ('teams','email')),day TEXT NOT NULL,
                cycle TEXT NOT NULL,days INTEGER,payload_json TEXT NOT NULL)''',
        )
        with self._transaction():
            for sql in statements:
                self._connection.execute(sql)
            self._connection.execute('PRAGMA application_id=' + str(self.application_id))
            self._connection.execute('PRAGMA user_version='+str(self.schema_version))

    def _validate(self):
        if self._one('PRAGMA user_version')[0] != self.schema_version or self._one('PRAGMA journal_mode')[0] != 'delete':
            raise ForeignDatabase('unsupported V2 directory schema')
        tables = {row[0] for row in self._connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'scope','passwords','jobs','requests','lockouts','lock_events','email_cycles','notices'} <= tables:
            raise ForeignDatabase('incomplete V2 directory store')

    def sync_accounts(self, accounts):
        accounts = tuple(dict.fromkeys(accounts))
        if len(accounts) > 10000:
            raise ValueError('scope too large')
        for account in accounts:
            nonempty(account, 'account', 256)
        with self._transaction():
            self._connection.execute('UPDATE scope SET enabled=0')
            self._connection.executemany('INSERT INTO scope VALUES(?,1) ON CONFLICT(account) DO UPDATE SET enabled=1', ((account,) for account in accounts))
            self._connection.execute("UPDATE jobs SET status='cancelled' WHERE status='pending' AND account IN (SELECT account FROM scope WHERE enabled=0)")

    def _job(self, key, account, kind, *, now, day=None, request=None, revision=None, step=0):
        self._connection.execute('INSERT OR IGNORE INTO jobs VALUES(?,?,?,?,?,?,?,?,?,NULL)',
            (key, account, kind, day, request, revision, step, stamp(now), 'pending'))

    def plan_day(self, *, now):
        day = day_at(now)
        with self._transaction():
            for row in self._connection.execute('SELECT account FROM scope WHERE enabled=1').fetchall():
                self._job(identity('daily', row[0], day), row[0], 'password', now=now, day=day)

    def request_refresh(self, request_id, accounts, *, now):
        nonempty(request_id, 'request_id', 256)
        accounts = tuple(sorted(set(accounts)))
        if not 1 <= len(accounts) <= 500:
            raise ValueError('manual request must contain 1..500 accounts')
        for account in accounts:
            nonempty(account, 'account', 256)
        digest = identity(accounts)
        with self._transaction():
            existing = self._one('SELECT digest FROM requests WHERE request_id=?', (request_id,))
            if existing and existing[0] != digest:
                raise ValueError('manual request identity conflict')
            if existing:
                return
            for account in accounts:
                if not self._one('SELECT 1 FROM scope WHERE account=? AND enabled=1', (account,)):
                    raise ValueError('manual request outside enabled scope')
            self._connection.execute('INSERT INTO requests VALUES(?,?)', (request_id, digest))
            for account in accounts:
                self._job(identity('manual', request_id, account), account, 'password', now=now, day=day_at(now), request=request_id)

    def _password(self, account):
        row = self._one('SELECT state_json FROM passwords WHERE account=?', (account,))
        return json.loads(row[0]) if row else {}

    def _save_password(self, account, state):
        self._connection.execute('INSERT INTO passwords VALUES(?,?) ON CONFLICT(account) DO UPDATE SET state_json=excluded.state_json',
                                 (account, json.dumps(state, separators=(',', ':'))))

    def password_view(self, account, *, now):
        stamp(now)
        state = self._password(account)
        if not state:
            return {'status': 'not_checked'}
        if state.get('error'):
            return {'status': 'unavailable'}
        if state.get('never_expires'):
            return {'status': 'never_expires'}
        if state.get('must_change'):
            return {'status': 'must_change'}
        expiry = datetime.fromisoformat(state['expires_at'])
        delta = (expiry.astimezone(BRASILIA).date() - now.astimezone(BRASILIA).date()).days
        return {'status': 'expired' if now >= expiry else 'valid', 'days_remaining': max(delta, 0),
                'expired_days': max(-delta, 0), 'checked_at': state['checked_at']}

    def record_lockout(self, account, event_key, *, at, locked):
        nonempty(event_key, 'event_key', 256)
        if type(locked) is not bool:
            raise ValueError('explicit lock state required')
        digest = identity(account, stamp(at), locked)
        with self._transaction():
            if not self._one('SELECT 1 FROM scope WHERE account=? AND enabled=1', (account,)):
                raise ValueError('lockout outside scope')
            previous = self._one('SELECT digest FROM lock_events WHERE event_key=?', (event_key,))
            if previous:
                if previous[0] != digest:
                    raise ValueError('conflicting lockout evidence')
                return
            self._connection.execute('INSERT INTO lock_events VALUES(?,?)', (event_key, digest))
            state = self.lockout_view(account)
            if state and state['checked_at'] and stamp(at) <= state['checked_at']:
                return
            if state and (stamp(at) < state['at'] or (stamp(at) == state['at'] and (locked or not state['locked']))):
                return
            self._connection.execute('INSERT INTO lockouts VALUES(?,?,?,?,NULL,NULL) ON CONFLICT(account) DO UPDATE SET revision=excluded.revision,at=excluded.at,locked=excluded.locked,checked_at=NULL,error=NULL',
                                     (account, event_key, stamp(at), int(locked)))
            self._connection.execute("UPDATE jobs SET status='cancelled' WHERE account=? AND kind='lockout' AND status='pending'", (account,))
            if locked:
                self._job(identity('lock', event_key, 0), account, 'lockout', now=at+timedelta(minutes=65), revision=event_key)

    def lockout_view(self, account):
        row = self._one('SELECT * FROM lockouts WHERE account=?', (account,))
        return dict(row) if row else None

    def recover_interrupted(self):
        """Startup only, after acquiring exclusive ownership; never during a read."""
        with self._transaction():
            rows = self._connection.execute("SELECT * FROM jobs WHERE status='running'").fetchall()
            for row in rows:
                if row['kind'] == 'password':
                    state = self._password(row['account'])
                    state['error'] = 'interrupted_query'
                    self._save_password(row['account'], state)
            self._connection.execute("UPDATE jobs SET status=CASE WHEN kind='lockout' THEN 'pending' ELSE 'failed' END,token=NULL WHERE status='running'")

    def run_due(self, reader, *, now, limit=1, clock=None):
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError('bounded directory work required')
        completed = 0
        with self._transaction():
            self._connection.execute("UPDATE jobs SET status='cancelled' WHERE kind='password' AND request_id IS NULL AND status='pending' AND day<?", (day_at(now),))
        for _ in range(limit):
            with self._transaction():
                job = self._one("SELECT j.* FROM jobs j JOIN scope s ON s.account=j.account WHERE j.status='pending' AND s.enabled=1 AND j.due<=? ORDER BY j.due,j.job_id LIMIT 1", (stamp(now),))
                if job is None:
                    break
                job = dict(job)
                job['query_started_at']=stamp(now)
                token = uuid4().hex
                self._connection.execute("UPDATE jobs SET status='running',token=? WHERE job_id=?", (token, job['job_id']))
            result, unexpected = None, None
            try:
                result = reader.read_password(job['account']) if job['kind']=='password' else reader.read_lockout(job['account'])
                expected = PasswordFacts if job['kind']=='password' else LockoutFacts
                if not isinstance(result, expected):
                    raise ValueError('invalid directory result')
            except DirectoryUnavailable:
                pass
            except Exception as exc:
                unexpected = exc
            with self._transaction():
                claimed = self._one("SELECT 1 FROM jobs WHERE job_id=? AND token=? AND status='running'", (job['job_id'], token))
                enabled = self._one('SELECT 1 FROM scope WHERE account=? AND enabled=1', (job['account'],))
                if claimed and enabled:
                    completed_at = max(now, clock()) if clock else now
                    self._finish(job, result if unexpected is None else None, completed_at)
                    self._on_finished(job,result if unexpected is None else None,completed_at)
                    self._connection.execute('UPDATE jobs SET status=? WHERE job_id=?', ('done' if result is not None and unexpected is None else 'failed', job['job_id']))
                elif claimed:
                    self._connection.execute("UPDATE jobs SET status='cancelled' WHERE job_id=?", (job['job_id'],))
            if unexpected:
                raise unexpected
            completed += 1
        return completed

    def _finish(self, job, result, now):
        account = job['account']
        if job['kind'] == 'password':
            state = self._password(account)
            previous_cycle = state.get('cycle')
            state.update(checked_at=stamp(now), error=None if result else 'directory_unavailable')
            if result:
                expires = stamp(result.expires_at) if result.expires_at else None
                last_set = stamp(result.last_set) if result.last_set else None
                cycle = identity(account, expires, last_set, result.never_expires, result.must_change)
                state.update(expires_at=expires, last_set=last_set, cycle=cycle,
                             never_expires=result.never_expires, must_change=result.must_change,last_success=stamp(now))
                if not job['request_id']:
                    state['daily_success'] = day_at(now)
                elif cycle != previous_cycle:
                    state['suppress_day'] = day_at(now)
            self._save_password(account, state)
            return
        state = self.lockout_view(account)
        if state is None or state['revision'] != job['revision']:
            return
        self._connection.execute('UPDATE lockouts SET checked_at=?,locked=?,error=? WHERE account=?',
            (job.get('query_started_at',stamp(now)), int(result.locked) if result else state['locked'], None if result else 'directory_unavailable', account))
        if result is not None and not result.locked:
            self._notice(identity('unlock', job['revision']), account, 'ad_unlocked', 'teams', day_at(now), job['revision'], None,created_at=now)
        elif job['step'] < 2:
            step = job['step'] + 1
            self._job(identity('lock', job['revision'], step), account, 'lockout', now=now+timedelta(minutes=5), revision=job['revision'], step=step)

    def _notice(self, key, account, kind, channel, day, cycle, days, payload=None,created_at=None):
        payload=dict(payload or {})
        if created_at is not None:
            payload['created_at_utc']=stamp(created_at)
        self._connection.execute('INSERT OR IGNORE INTO notices VALUES(?,?,?,?,?,?,?,?)',
            (key, account, kind, channel, day, cycle, days, json.dumps(payload, separators=(',', ':'))))

    def plan_notices(self, *, now):
        day = day_at(now)
        with self._transaction():
            if self._one("SELECT 1 FROM jobs WHERE kind='password' AND request_id IS NULL AND day=? AND status IN ('pending','running') LIMIT 1", (day,)):
                return
            active = []
            for row in self._connection.execute('SELECT account FROM scope WHERE enabled=1').fetchall():
                state = self._password(row[0])
                if state.get('daily_success') == day and state.get('suppress_day') != day:
                    view = self.password_view(row[0], now=now)
                    if view['status'] in {'valid', 'expired'}:
                        active.append((row[0], state, view))
            expired = [row for row in active if row[2]['status'] == 'expired' and row[2]['expired_days']>=EXPIRED_NOTICE_AFTER_DAYS]
            if expired:
                teams_payload={'accounts':[{'account':row[0],'cycle':row[1]['cycle'],
                    'expired_days':row[2]['expired_days']} for row in sorted(expired,key=lambda row:row[0])]}
                self._notice(identity('daily-expired-summary-after-7-days',day),'expiry-summary',
                    'password_expired_summary','teams',day,day,None,teams_payload,created_at=now)
            if now.astimezone(BRASILIA).weekday() == 4 and expired:
                payload = {'accounts': [{'account': row[0], 'expired_days': row[2]['expired_days']} for row in expired]}
                self._notice(identity('friday-after-7-days', day), 'expiry-summary', 'password_expired_summary', 'email', day, day, None, payload,created_at=now)
                self._connection.executemany('INSERT OR IGNORE INTO email_cycles VALUES(?)', ((identity('after-7-days',row[1]['cycle']),) for row in expired))
            for account, state, view in active:
                cycle = state['cycle']
                if view['status'] == 'expired' and view['expired_days']>=EXPIRED_NOTICE_AFTER_DAYS:
                    email_cycle=identity('after-7-days',cycle)
                    if not self._one('SELECT 1 FROM email_cycles WHERE cycle=?', (email_cycle,)):
                        self._notice(identity('expired-after-7-days', cycle, 'email'), account, 'password_expired', 'email', day, cycle, view['expired_days'],created_at=now)
                        self._connection.execute('INSERT INTO email_cycles VALUES(?)', (email_cycle,))

    def notices(self):
        """Test inspection only; these are durable intents, never sent messages."""
        return tuple(dict(row) for row in self._connection.execute('SELECT * FROM notices ORDER BY rowid'))

    def _on_finished(self,job,result,now):
        """Transactional audit extension used by the fresh integrated profile."""


class IntegratedDirectoryTasks(DirectoryTasks):
    schema_version=2

    def _initialize(self):
        super()._initialize()
        with self._transaction():
            self._connection.execute('''CREATE TABLE query_audit(job_id TEXT PRIMARY KEY,account TEXT NOT NULL,
                kind TEXT NOT NULL,started_at TEXT NOT NULL,finished_at TEXT NOT NULL,result TEXT NOT NULL)''')
            self._connection.execute('CREATE INDEX idx_query_account ON query_audit(account,kind,finished_at)')

    def _validate(self):
        super()._validate()
        self._connection.execute('SELECT job_id FROM query_audit LIMIT 0')

    def _on_finished(self,job,result,now):
        state='unavailable' if result is None else ('locked' if result.locked else 'unlocked') if job['kind']=='lockout' else 'password_read'
        self._connection.execute('INSERT OR IGNORE INTO query_audit VALUES(?,?,?,?,?,?)',
            (job['job_id'],job['account'],job['kind'],job['query_started_at'],stamp(now),state))
