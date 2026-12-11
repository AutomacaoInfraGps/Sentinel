"""Threshold equivalence and bounded work with synthetic SQLite rows."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest

from alertad.persistence import EventStore, _has_multiple_authentication_origins


class OriginThresholdTests(unittest.TestCase):
    def test_threshold_matches_distinct_count_including_nulls_and_boundaries(self):
        with tempfile.TemporaryDirectory() as folder:
            store = EventStore(Path(folder) / 'test.db', database_mode='dry_run')
            with closing(sqlite3.connect(store.database_path)) as connection:
                cases = [[], [(None, None)], [(None, 'one')], [('one', None), (None, 'two')],
                         [('one', None), (None, 'two'), ('three', 'ignored')],
                         [('', 'unused'), (None, ''), ('two', None), (None, 'three')]]
                for origins in cases:
                    connection.execute('DELETE FROM authentication_events')
                    rows = []
                    for i, (ip, station) in enumerate(origins):
                        rows.append((str(i), 'synthetic', 4771, '2026-12-02T12:00:00+00:00',
                                     '2026-12-02T12:00:01+00:00', i, 'dc.test', 'failure',
                                     '0x18', None, ip, station, None, None, 0, '[]'))
                    # These rows must not contribute: lower boundary, success, other account.
                    for key, sid, at, outcome in [
                        ('left', 'synthetic', '2026-12-02T11:00:00+00:00', 'failure'),
                        ('success', 'synthetic', '2026-12-02T12:00:00+00:00', 'success'),
                        ('other', 'other', '2026-12-02T12:00:00+00:00', 'failure'),
                        ('future', 'synthetic', '2026-12-02T12:00:01+00:00', 'failure'),
                    ]:
                        rows.append((key, sid, 4771, at, at, 999, 'dc.test', outcome,
                                     None, None, key, None, None, None, 0, '[]'))
                    connection.executemany('INSERT INTO authentication_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', rows)
                    params = ('synthetic', '2026-12-02T11:00:00+00:00', '2026-12-02T12:00:00+00:00')
                    original = connection.execute("""SELECT COUNT(DISTINCT COALESCE(ip_address,workstation))
                        FROM authentication_events WHERE account_sid=? AND outcome='failure'
                        AND occurred_at_utc>? AND occurred_at_utc<=?""", params).fetchone()[0]
                    self.assertEqual(_has_multiple_authentication_origins(connection, *params), original >= 3)

    def test_stops_early_when_three_origins_are_found(self):
        with tempfile.TemporaryDirectory() as folder:
            store = EventStore(Path(folder) / 'test.db', database_mode='dry_run')
            with closing(sqlite3.connect(store.database_path)) as connection:
                end = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
                connection.executemany('INSERT INTO authentication_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    [(str(i), 'synthetic', 4771, (end - timedelta(seconds=i % 3500)).isoformat(), '2026-12-02T12:00:01+00:00', i,
                      'dc.test', 'failure', '0x18', None, 'origin-' + str(i % 4), None, None, None, 0, '[]')
                     for i in range(10000)])
                connection.execute("CREATE INDEX synthetic_cover ON authentication_events(account_sid,occurred_at_utc,ip_address,workstation) WHERE outcome='failure'")
                connection.commit()
                progress_calls = [0]
                def progress():
                    progress_calls[0] += 1
                    return int(progress_calls[0] > 100)
                connection.set_progress_handler(progress, 100)
                try:
                    self.assertTrue(_has_multiple_authentication_origins(
                        connection, 'synthetic', '2026-12-02T11:00:00+00:00', '2026-12-02T12:00:00+00:00'))
                    self.assertLess(progress_calls[0], 100)
                finally:
                    connection.set_progress_handler(None, 0)


if __name__ == '__main__':
    unittest.main()
