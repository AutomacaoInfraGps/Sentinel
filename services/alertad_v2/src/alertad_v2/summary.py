"""Bounded read-only review after finite HML; never prints evidence or identities."""
from contextlib import closing
from pathlib import Path
import sqlite3
import time


def summarize_effects(path):
    path = Path(path).resolve(strict=True)
    with path.open('rb') as stream:
        header = stream.read(72)
    if header[:16] != b'SQLite format 3\0' or int.from_bytes(header[68:72], 'big') != 0x41444532:
        raise ValueError('not a V2 effect database')
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=0.2)) as connection:
        connection.execute('PRAGMA query_only=ON')
        deadline = time.monotonic() + 2
        connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        connection.execute('BEGIN')
        if connection.execute('PRAGMA user_version').fetchone()[0] not in {1,2}:
            raise ValueError('unsupported V2 effects schema')
        processed = {'applied': 0, 'filtered': 0, 'quarantined': 0}
        for disposition, count in connection.execute('SELECT disposition,COUNT(*) FROM processed GROUP BY disposition'):
            processed[disposition if disposition in processed else 'unknown'] = count
        alerts = {}
        allowed = {'critical', 'preventive', 'locked', 'unlocked', 'after_lockout'}
        for kind, count in connection.execute('SELECT kind,COUNT(*) FROM alerts GROUP BY kind'):
            label = kind if kind in allowed else 'other'
            alerts[label] = alerts.get(label, 0) + count
        accounts = connection.execute('SELECT COUNT(*),COALESCE(SUM(locked=1),0) FROM accounts').fetchone()
        queued = connection.execute("SELECT COUNT(*) FROM outbox WHERE channel='internal' AND status='pending'").fetchone()[0]
        reference = connection.execute("SELECT value FROM metadata WHERE key='clock'").fetchone()
        return {'status': 'OK', 'mode': 'readonly_v2_effects_summary', 'totals_scope': 'all_retained_effects',
                'processed': processed, 'accounts_with_applied_events': accounts[0],
                'locked_accounts_at_reference': accounts[1], 'alerts': alerts,
                'internal_outbox_pending': queued, 'state_reference_utc': reference[0] if reference else None,
                'worker_started': False, 'messages_sent': False, 'database_changed': False}
