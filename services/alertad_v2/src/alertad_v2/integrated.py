"""Fresh integrated effects schema. Never implicitly upgrades existing HML data."""
from datetime import timezone
import json

from .database import ForeignDatabase
from .detection import EffectStore, stamp
from .directory_tasks import BRASILIA


class IntegratedEffects(EffectStore):
    schema_version = 2

    def _initialize(self):
        super()._initialize()
        with self._transaction():
            self._connection.execute('''CREATE TABLE daily_counts(account_id TEXT NOT NULL,day TEXT NOT NULL,
                successes INTEGER NOT NULL,failures INTEGER NOT NULL,negotiations INTEGER NOT NULL,after_lockout INTEGER NOT NULL,PRIMARY KEY(account_id,day))''')
            self._connection.execute('''CREATE TABLE event_details(event_key TEXT PRIMARY KEY,account_id TEXT NOT NULL,
                kind TEXT NOT NULL,occurred_at TEXT NOT NULL,event_id INTEGER NOT NULL,outcome TEXT,fields_json TEXT NOT NULL,
                day TEXT NOT NULL,after_lockout INTEGER NOT NULL,explicit_blocked INTEGER NOT NULL)''')
            self._connection.execute('CREATE INDEX idx_details_account ON event_details(account_id,kind,occurred_at,event_key)')
            self._connection.execute('CREATE INDEX idx_alerts_month ON alerts(occurred_at,account_id,kind)')
            self._connection.execute('''CREATE TABLE latest_activity(account_id TEXT PRIMARY KEY,occurred_at TEXT NOT NULL,
                origin TEXT)''')

    def _validate(self):
        super()._validate()
        tables = {row[0] for row in self._connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'daily_counts','event_details','latest_activity'} <= tables:
            raise ForeignDatabase('incomplete integrated effects projection')

    def _on_applied(self, event, normalized):
        body = json.loads(event.payload_json)
        fields = {key:body.get(key) for key in ('status','substatus','ip_address','workstation','source_computer',
                                               'logon_type','authentication_package')}
        day=event.occurred_at.astimezone(BRASILIA).date().isoformat()
        explicit=False
        for key in ('status','substatus'):
            try:
                explicit=explicit or (body.get(key) is not None and int(body[key],16)==0xC0000234)
            except (ValueError,TypeError):
                pass
        lock=self._one("SELECT event_id FROM event_details WHERE account_id=? AND kind='lockout' AND occurred_at<=? ORDER BY occurred_at DESC,CASE WHEN event_id=4767 THEN 0 ELSE 1 END LIMIT 1",
                       (normalized.account,stamp(event.occurred_at)))
        after=normalized.outcome=='failure' and (explicit or (lock is not None and lock[0]==4740))
        self._connection.execute('INSERT INTO event_details VALUES(?,?,?,?,?,?,?,?,?,?)',
            (event.event_key,normalized.account,normalized.kind,stamp(event.occurred_at),normalized.event_id,
             normalized.outcome,json.dumps(fields,separators=(',',':')),day,int(after),int(explicit)))
        if normalized.kind == 'authentication':
            self._connection.execute('''INSERT INTO daily_counts VALUES(?,?,?,?,?,?) ON CONFLICT(account_id,day)
                DO UPDATE SET successes=successes+excluded.successes,failures=failures+excluded.failures,
                negotiations=negotiations+excluded.negotiations,after_lockout=after_lockout+excluded.after_lockout''',
                (normalized.account,day,int(normalized.outcome=='success'),int(normalized.outcome=='failure'),int(normalized.outcome=='negotiation'),int(after)))
            origin = body.get('workstation') or body.get('ip_address') or None
            self._connection.execute('''INSERT INTO latest_activity VALUES(?,?,?) ON CONFLICT(account_id)
                DO UPDATE SET occurred_at=excluded.occurred_at,origin=excluded.origin
                WHERE excluded.occurred_at>=latest_activity.occurred_at''',
                (normalized.account,stamp(event.occurred_at),origin))
        else:
            at=stamp(event.occurred_at)
            next_lock=self._one("SELECT MIN(occurred_at) FROM event_details WHERE account_id=? AND kind='lockout' AND occurred_at>?",(normalized.account,at))[0]
            end=next_lock or '9999'
            unlock=self._one("SELECT 1 FROM event_details WHERE account_id=? AND kind='lockout' AND occurred_at=? AND event_id=4767",(normalized.account,at))
            locked=normalized.event_id==4740 and not unlock
            changed=self._connection.execute("""SELECT day,SUM(CASE WHEN explicit_blocked=1 OR ?=1 THEN 1 ELSE 0 END-after_lockout) AS delta
                FROM event_details WHERE account_id=? AND kind='authentication' AND outcome='failure'
                AND occurred_at>=? AND occurred_at<? GROUP BY day""",(int(locked),normalized.account,at,end)).fetchall()
            self._connection.execute("""UPDATE event_details SET after_lockout=CASE WHEN explicit_blocked=1 OR ?=1 THEN 1 ELSE 0 END
                WHERE account_id=? AND kind='authentication' AND outcome='failure' AND occurred_at>=? AND occurred_at<?""",
                (int(locked),normalized.account,at,end))
            for row in changed:
                self._connection.execute('UPDATE daily_counts SET after_lockout=after_lockout+? WHERE account_id=? AND day=?',(row['delta'],normalized.account,row['day']))
