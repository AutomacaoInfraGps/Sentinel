"""Incremental bench rules and transactional effects; no external delivery client."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json

from .contracts import MAX_BATCH_EVENTS, PendingEvent, nonempty
from .database import LocalDatabase, ForeignDatabase
from .journal import EvidenceConflict
from .scheduling import PrioritizedReader


def stamp(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError('timezone-aware clock required')
    return value.astimezone(timezone.utc).isoformat(timespec='microseconds')


@dataclass(frozen=True)
class NormalizedEvent:
    account: str
    name: str
    kind: str
    event_id: int
    outcome: str | None

    @classmethod
    def parse(cls, envelope, now):
        body = json.loads(envelope.payload_json)
        account, name = body.get('account_id'), body.get('account_name')
        nonempty(account, 'account_id', 256)
        nonempty(name, 'account_name', 256)
        kind, code, outcome = body.get('kind'), body.get('event_id'), body.get('outcome')
        for field in ('status','substatus'):
            if body.get(field) is not None:
                try:
                    if not isinstance(body[field],str) or not 0<=int(body[field],16)<=0xFFFFFFFF:
                        raise ValueError('invalid result code')
                except (ValueError,TypeError):
                    raise ValueError('invalid result code') from None
        if envelope.occurred_at > now:
            raise ValueError('future occurrence requires reconciliation')
        if type(code) is not int:
            raise ValueError('invalid event id')
        if kind == 'authentication':
            if code not in {4624, 4625, 4768, 4771, 4776} or outcome not in {'success', 'failure','negotiation'}:
                raise ValueError('invalid authentication')
            if (code == 4624 and outcome != 'success') or (code == 4625 and outcome != 'failure') or (code==4771 and outcome=='success'):
                raise ValueError('inconsistent authentication outcome')
            # Interpret protocol semantics without changing the raw envelope or
            # event identity already captured by the original HML adapter.
            status=body.get('status')
            if code in {4768,4771} and status is not None and int(status,16)==0x19:
                outcome='negotiation'
        elif kind != 'lockout' or code not in {4740, 4767}:
            raise ValueError('unsupported event kind')
        return cls(account, name, kind, code, outcome)


class EffectStore(LocalDatabase):
    application_id = 0x41444532
    schema_version = 1

    def __init__(self, path, *, scope=None, busy_timeout_ms=100):
        self.scope = scope
        super().__init__(path, busy_timeout_ms=busy_timeout_ms)

    def _initialize(self):
        statements = (
            'CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL)',
            'CREATE TABLE exceptions(name TEXT PRIMARY KEY)',
            'CREATE TABLE processed(event_key TEXT PRIMARY KEY,digest TEXT NOT NULL,disposition TEXT NOT NULL)',
            'CREATE TABLE quarantine(event_key TEXT PRIMARY KEY,reason TEXT NOT NULL)',
            '''CREATE TABLE accounts(account_id TEXT PRIMARY KEY,name TEXT NOT NULL,
                failures_hour INTEGER NOT NULL DEFAULT 0,level INTEGER NOT NULL DEFAULT 0,
                successes_total INTEGER NOT NULL DEFAULT 0,failures_total INTEGER NOT NULL DEFAULT 0,
                locked INTEGER,lock_at TEXT,lock_key TEXT)''',
            '''CREATE TABLE window_entries(event_key TEXT PRIMARY KEY,account_id TEXT NOT NULL,
                protocol INTEGER NOT NULL,occurred_at TEXT NOT NULL)''',
            'CREATE INDEX idx_window_expire ON window_entries(occurred_at)',
            'CREATE INDEX idx_window_account ON window_entries(account_id,occurred_at)',
            '''CREATE TABLE window_counts(account_id TEXT NOT NULL,protocol INTEGER NOT NULL,
                total INTEGER NOT NULL CHECK(total>=0),PRIMARY KEY(account_id,protocol))''',
            '''CREATE TABLE alerts(alert_id TEXT PRIMARY KEY,account_id TEXT NOT NULL,kind TEXT NOT NULL,
                occurred_at TEXT NOT NULL,created_at TEXT NOT NULL,failure_count INTEGER NOT NULL,
                context_complete INTEGER NOT NULL DEFAULT 0)''',
            'CREATE INDEX idx_alert_cooldown ON alerts(account_id,kind,created_at)',
            '''CREATE TABLE outbox(alert_id TEXT PRIMARY KEY REFERENCES alerts(alert_id),
                channel TEXT NOT NULL CHECK(channel='internal'),status TEXT NOT NULL CHECK(status='pending'))''',
        )
        with self._transaction():
            for sql in statements:
                self._connection.execute(sql)
            self._connection.execute('PRAGMA application_id=' + str(self.application_id))
            self._connection.execute('PRAGMA user_version=' + str(self.schema_version))

    def _validate(self):
        if self._one('PRAGMA user_version')[0] != self.schema_version or self._one('PRAGMA journal_mode')[0] != 'delete':
            raise ForeignDatabase('unsupported V2 effect store')
        tables = {row[0] for row in self._connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'metadata','accounts','processed','window_entries','window_counts','alerts','outbox','quarantine','exceptions'} <= tables:
            raise ForeignDatabase('incomplete V2 effect store')

    def set_access_exceptions(self, names):
        names = tuple(names)
        if len(names) > 500:
            raise ValueError('too many exceptions')
        for name in names:
            nonempty(name, 'exception', 256)
        with self._transaction():
            self._connection.execute('DELETE FROM exceptions')
            self._connection.executemany('INSERT OR IGNORE INTO exceptions VALUES(?)', ((name.casefold(),) for name in names))

    def _expire(self, now):
        instant = stamp(now)
        previous = self._one("SELECT value FROM metadata WHERE key='clock'")
        if previous and instant < previous[0]:
            raise ValueError('processing clock cannot move backwards')
        start = stamp(now - timedelta(hours=1))
        expired = self._connection.execute('''SELECT account_id,protocol,COUNT(*) AS n FROM window_entries
            WHERE occurred_at<=? GROUP BY account_id,protocol''', (start,)).fetchall()
        for row in expired:
            self._connection.execute('UPDATE window_counts SET total=total-? WHERE account_id=? AND protocol=?',
                                     (row['n'], row['account_id'], row['protocol']))
        self._connection.execute('DELETE FROM window_entries WHERE occurred_at<=?', (start,))
        for account in {row['account_id'] for row in expired}:
            count = self._count(account)
            self._connection.execute('UPDATE accounts SET failures_hour=?,level=? WHERE account_id=?',
                                     (count, min(count, 3), account))
        self._connection.execute("INSERT INTO metadata VALUES('clock',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (instant,))

    def _count(self, account):
        return self._one('SELECT COALESCE(MAX(total),0) FROM window_counts WHERE account_id=?', (account,))[0]

    def _alert(self, account, kind, trigger, occurred_at, now, count):
        identity = hashlib.sha256(json.dumps([account, kind, trigger], separators=(',', ':')).encode()).hexdigest()
        inserted = self._connection.execute('INSERT OR IGNORE INTO alerts VALUES(?,?,?,?,?,?,0)',
            (identity, account, kind, stamp(occurred_at), stamp(now), count)).rowcount
        if inserted:
            self._connection.execute("INSERT INTO outbox VALUES(?,'internal','pending')", (identity,))

    def apply(self, rows: tuple[PendingEvent, ...], *, now: datetime):
        stamp(now)
        if not isinstance(rows, tuple) or not 1 <= len(rows) <= MAX_BATCH_EVENTS:
            raise ValueError('effect batch must contain 1..500 entries')
        if any(not isinstance(row, PendingEvent) for row in rows):
            raise ValueError('invalid effect entry')
        touched = {}
        with self._transaction():
            self._expire(now)
            for row in rows:
                event = row.envelope
                previous = self._one('SELECT digest FROM processed WHERE event_key=?', (event.event_key,))
                if previous:
                    if previous[0] != event.digest:
                        raise EvidenceConflict('processed event identity has conflicting evidence')
                    continue
                if json.loads(event.payload_json).get('kind') == 'ignored':
                    self._connection.execute('INSERT INTO processed VALUES(?,?,?)', (event.event_key, event.digest, 'filtered'))
                    continue
                try:
                    normalized = NormalizedEvent.parse(event, now)
                    payload = json.loads(event.payload_json)
                    if payload.get('identity_source') == 'windows_xml':
                        if self.scope is None:
                            raise ValueError('explicit scope required for Windows evidence')
                        account = self.scope.resolve(payload.get('raw_target_sid'), payload.get('raw_target_name', ''),
                                                     payload.get('raw_target_domain', ''), payload.get('source_computer', ''))
                        if account is None:
                            self._connection.execute('INSERT INTO processed VALUES(?,?,?)', (event.event_key, event.digest, 'filtered'))
                            continue
                        normalized = NormalizedEvent(account, self.scope.accounts[account], normalized.kind,
                                                     normalized.event_id, normalized.outcome)
                except ValueError:
                    self._connection.execute('INSERT INTO quarantine VALUES(?,?)', (event.event_key, 'invalid_normalized_event'))
                    self._connection.execute('INSERT INTO processed VALUES(?,?,?)', (event.event_key, event.digest, 'quarantined'))
                    continue
                account = normalized.account
                self._connection.execute('INSERT OR IGNORE INTO accounts(account_id,name) VALUES(?,?)', (account, normalized.name))
                state = self.account(account)
                if account not in touched:
                    touched[account] = {'before': state['level'], 'trigger': event.event_key,
                                        'at': event.occurred_at, 'name': normalized.name,'blocked_attempt':None}
                else:
                    touched[account]['at'] = max(touched[account]['at'], event.occurred_at)
                if normalized.kind == 'authentication':
                    if normalized.outcome=='failure' and event.occurred_at>now-timedelta(hours=1):
                        if any(value is not None and int(value,16)==0xC0000234 for value in
                               (json.loads(event.payload_json).get('status'),json.loads(event.payload_json).get('substatus'))):
                            touched[account]['blocked_attempt']=(event.event_key,stamp(event.occurred_at))
                    if normalized.outcome in {'failure','success'}:
                        column = 'failures_total' if normalized.outcome == 'failure' else 'successes_total'
                        self._connection.execute('UPDATE accounts SET ' + column + '=' + column + '+1 WHERE account_id=?', (account,))
                    if normalized.outcome == 'failure' and now - timedelta(hours=1) < event.occurred_at <= now:
                        self._connection.execute('INSERT INTO window_entries VALUES(?,?,?,?)',
                            (event.event_key, account, normalized.event_id, stamp(event.occurred_at)))
                        self._connection.execute('''INSERT INTO window_counts VALUES(?,?,1) ON CONFLICT(account_id,protocol)
                            DO UPDATE SET total=total+1''', (account, normalized.event_id))
                        touched[account]['trigger'] = event.event_key
                else:
                    at = stamp(event.occurred_at)
                    locked = normalized.event_id == 4740
                    # At the same instant, explicit unlock wins regardless of arrival order.
                    if state['lock_at'] is None or at > state['lock_at'] or (at == state['lock_at'] and not locked and state['locked']):
                        self._connection.execute('UPDATE accounts SET locked=?,lock_at=?,lock_key=? WHERE account_id=?',
                                                 (int(locked), at, event.event_key, account))
                        if event.occurred_at > now - timedelta(hours=1):
                            self._alert(account, 'locked' if locked else 'unlocked', event.event_key,
                                        event.occurred_at, now, self._count(account))
                self._on_applied(event, normalized)
                self._connection.execute('INSERT INTO processed VALUES(?,?,?)', (event.event_key, event.digest, 'applied'))
            for account, info in touched.items():
                count = self._count(account)
                level = min(count, 3)
                excluded = self._one('SELECT 1 FROM exceptions WHERE name=?', (info['name'].casefold(),)) is not None
                if not excluded:
                    if level >= 2 and level > info['before']:
                        self._alert(account, 'critical' if level >= 3 else 'preventive', info['trigger'], info['at'], now, count)
                    state = self.account(account)
                    if state['locked'] or info['blocked_attempt']:
                        attempt = info['blocked_attempt'] or self._one('SELECT event_key,occurred_at FROM window_entries WHERE account_id=? AND occurred_at>=? ORDER BY occurred_at LIMIT 1',
                                                                      (account, state['lock_at']))
                        sent = self._one("SELECT 1 FROM alerts WHERE account_id=? AND kind='after_lockout' AND created_at>? LIMIT 1",
                                         (account, stamp(now - timedelta(hours=1))))
                        if attempt and not sent:
                            self._alert(account, 'after_lockout', attempt[0], datetime.fromisoformat(attempt[1]), now, count)
                self._connection.execute('UPDATE accounts SET failures_hour=?,level=? WHERE account_id=?', (count, level, account))
        return len(rows)

    def tick(self, *, now):
        with self._transaction():
            self._expire(now)

    def _on_applied(self, event, normalized):
        """Transactional extension point; base HML schema intentionally has no projection."""

    def account(self, account):
        row = self._one('SELECT * FROM accounts WHERE account_id=?', (account,))
        return dict(row) if row else None

    def alerts(self):
        return tuple(dict(row) for row in self._connection.execute('SELECT * FROM alerts ORDER BY rowid'))

    def outbox(self):
        return tuple(dict(row) for row in self._connection.execute('SELECT * FROM outbox ORDER BY rowid'))

    def quarantine_count(self):
        return self._one('SELECT COUNT(*) FROM quarantine')[0]


class EventProcessor:
    def __init__(self, journal, effects):
        self.journal = journal
        self.effects = effects
        self.reader = PrioritizedReader(journal)

    def process_once(self, *, now, limit=MAX_BATCH_EVENTS):
        rows = self.reader.next_batch(limit=limit)
        if not rows:
            self.effects.tick(now=now)
            return 0
        self.effects.apply(rows, now=now)
        self.journal.acknowledge_processed(row.envelope.event_key for row in rows)
        return len(rows)
