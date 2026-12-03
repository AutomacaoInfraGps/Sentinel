"""Dedicated command DB: web identity never writes capture, effects or AD stores."""
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
from uuid import uuid4

from .database import LocalDatabase, ForeignDatabase
from .detection import stamp
from .contracts import nonempty


class CommandMailbox(LocalDatabase):
    application_id = 0x41444332

    def __init__(self, path, *, create=False):
        if not create and not Path(path).is_file():
            raise FileNotFoundError('command mailbox not prepared')
        super().__init__(path)

    def _initialize(self):
        with self._transaction():
            self._connection.execute('CREATE TABLE worker(account TEXT PRIMARY KEY,heartbeat TEXT NOT NULL)')
            self._connection.execute('''CREATE TABLE commands(id TEXT PRIMARY KEY,digest TEXT NOT NULL,targets TEXT NOT NULL,
                status TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,checked INTEGER NOT NULL,failed INTEGER NOT NULL)''')
            self._connection.execute('CREATE INDEX idx_commands_pending ON commands(status,created_at)')
            self._connection.execute('PRAGMA application_id='+str(self.application_id))
            self._connection.execute('PRAGMA user_version=1')

    def _validate(self):
        if self._one('PRAGMA user_version')[0]!=1 or self._one('PRAGMA journal_mode')[0]!='delete':
            raise ForeignDatabase('unsupported command mailbox')
        self._connection.execute('SELECT id,status FROM commands LIMIT 0')

    def touch(self, accounts, *, now):
        accounts = tuple(sorted(set(accounts)))
        if not 1<=len(accounts)<=10000:
            raise ValueError('bounded worker scope required')
        for account in accounts:
            nonempty(account,'account',256)
        with self._transaction():
            self._connection.execute('DELETE FROM worker')
            self._connection.executemany('INSERT INTO worker VALUES(?,?)',((account,stamp(now)) for account in accounts))

    def request(self, accounts, *, now, request_id=None):
        accounts=tuple(sorted(set(accounts)))
        if not 1<=len(accounts)<=500:
            raise ValueError('bounded manual scope required')
        for account in accounts:
            nonempty(account,'account',256)
        body=json.dumps(accounts,separators=(',',':'))
        digest=hashlib.sha256(body.encode()).hexdigest()
        identifier=request_id or uuid4().hex
        if not re.fullmatch('[a-f0-9]{32}',identifier):
            raise ValueError('invalid request identity')
        with self._transaction():
            worker=self._connection.execute('SELECT account,heartbeat FROM worker').fetchall()
            if {row[0] for row in worker}!=set(accounts) or any((now-datetime.fromisoformat(row[1])).total_seconds()>90 for row in worker):
                return {'status':'unavailable','message':'AD: worker indisponível ou com escopo incompleto.'}
            existing=self._one('SELECT digest FROM commands WHERE id=?',(identifier,))
            if existing:
                if existing[0]!=digest:
                    raise ValueError('manual identity conflict')
                return self.status(identifier,now=now)
            old=self._one("SELECT id FROM commands WHERE digest=? AND status IN ('pending','running') AND created_at>? ORDER BY created_at DESC LIMIT 1",
                          (digest,stamp(now-timedelta(minutes=15))))
            if old:
                return dict(self.status(old[0],now=now),reused=True)
            count=self._one("SELECT COUNT(*) FROM commands WHERE status IN ('pending','running')")[0]
            if count>=128:
                raise RuntimeError('manual queue full')
            self._connection.execute('INSERT INTO commands VALUES(?,?,?,?,?,?,0,0)',
                (identifier,digest,body,'pending',stamp(now),stamp(now)))
        return self.status(identifier,now=now)

    def status(self, identifier, *, now):
        if not isinstance(identifier,str) or not re.fullmatch('[a-f0-9]{32}',identifier):
            raise LookupError('manual request not found')
        row=self._one('SELECT id,status,created_at,updated_at,checked,failed FROM commands WHERE id=?',(identifier,))
        if row is None:
            raise LookupError('manual request not found')
        result=dict(row)
        if result['status'] in {'pending','running'} and now-datetime.fromisoformat(result['created_at'])>=timedelta(minutes=15):
            result['status']='expired'
        return result

    def consume(self, tasks, *, now):
        rows=self._connection.execute("SELECT id,targets,created_at FROM commands WHERE status IN ('pending','running') ORDER BY created_at LIMIT 4").fetchall()
        for row in rows:
            if now-datetime.fromisoformat(row['created_at'])>=timedelta(minutes=15):
                with tasks._transaction():
                    tasks._connection.execute("UPDATE jobs SET status='cancelled' WHERE request_id=? AND status='pending'",(row['id'],))
                with self._transaction():
                    self._connection.execute("UPDATE commands SET status='expired',updated_at=? WHERE id=?",(stamp(now),row['id']))
                continue
            try:
                targets=json.loads(row['targets'])
                if not isinstance(targets,list) or not 1<=len(targets)<=500 or any(not isinstance(value,str) for value in targets):
                    raise ValueError('invalid manual targets')
                tasks.request_refresh(row['id'],targets,now=now)
            except (ValueError,TypeError):
                with self._transaction():
                    self._connection.execute("UPDATE commands SET status='failed',failed=1,updated_at=? WHERE id=?",(stamp(now),row['id']))
                continue
            states=tasks._connection.execute('SELECT status,COUNT(*) FROM jobs WHERE request_id=? GROUP BY status',(row['id'],)).fetchall()
            counts={item[0]:item[1] for item in states}
            complete=not(counts.get('pending',0)+counts.get('running',0))
            failed=counts.get('failed',0)+counts.get('cancelled',0)
            state=('partial' if failed else 'done') if complete else 'running'
            with self._transaction():
                self._connection.execute('UPDATE commands SET status=?,checked=?,failed=?,updated_at=? WHERE id=?',
                    (state,counts.get('done',0)+failed,failed,stamp(now),row['id']))
