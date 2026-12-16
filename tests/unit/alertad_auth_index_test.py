"""Optional index equivalence tests on temporary synthetic databases only."""
from contextlib import closing
import importlib.util
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'services/alertad_v1/src'))
from alertad.persistence import EventStore
from alertad.contracts import EventCheckpoint, CheckpointAdvance

spec = importlib.util.spec_from_file_location('hml_auth_index', ROOT / 'scripts/optimize_alertad_hml_index.py')
optimizer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(optimizer)


class AuthIndexTests(unittest.TestCase):
    def test_index_preserves_rows_checkpoints_schema_and_query_results(self):
        with tempfile.TemporaryDirectory() as folder:
            store = EventStore(Path(folder) / 'test.db', database_mode='dry_run')
            store.advance_checkpoint(CheckpointAdvance(None, EventCheckpoint('forwardedevents', 'synthetic', 'generation', 10)))
            with closing(sqlite3.connect(store.database_path)) as connection:
                connection.executemany(
                    'INSERT INTO authentication_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    [(str(i), 'account-a' if i % 3 else 'account-b', (4625, 4771, 4776)[i % 3],
                      '2026-12-02T12:00:00+00:00', '2026-12-02T12:01:00+00:00', i,
                      'dc.example.test', 'failure' if i % 5 else 'success', '0x18', None,
                      '192.0.2.1' if i % 2 else None, 'station.test', None, None, 0, '[]')
                     for i in range(30)],
                )
                connection.commit()
                queries = [
                    "SELECT event_id,COUNT(*) FROM authentication_events WHERE account_sid=? AND outcome='failure' AND occurred_at_utc>? AND occurred_at_utc<=? GROUP BY event_id",
                    "SELECT COUNT(DISTINCT COALESCE(ip_address,workstation)) FROM authentication_events WHERE account_sid=? AND outcome='failure' AND occurred_at_utc>? AND occurred_at_utc<=?",
                ]
                params = ('account-a', '2026-12-02T11:00:00+00:00', '2026-12-02T12:00:00+00:00')
                before = [connection.execute(sql, params).fetchall() for sql in queries]
                rows = [line for line in connection.iterdump() if line.startswith('INSERT INTO')]
                optimizer.validate(connection)
                connection.execute(optimizer.INDEX_SQL)
                connection.commit()
                self.assertEqual(before, [connection.execute(sql, params).fetchall() for sql in queries])
                self.assertEqual(rows, [line for line in connection.iterdump() if line.startswith('INSERT INTO')])
                self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], 7)
                self.assertEqual(connection.execute('PRAGMA quick_check').fetchone()[0], 'ok')
                # Verify the actual SQL can be answered from the new covering index.
                for sql in queries:
                    plan = ' '.join(row[3] for row in connection.execute('EXPLAIN QUERY PLAN ' + sql, params))
                    self.assertIn('COVERING INDEX ' + optimizer.INDEX, plan)
                with self.assertRaisesRegex(ValueError, 'already_exists'):
                    optimizer.validate(connection)
            self.assertEqual(store.get_checkpoint('forwardedevents').sequence, 10)
            # Existing worker validation accepts this optional performance index.
            EventStore(store.database_path, database_mode='dry_run')

    def test_refuses_production_database(self):
        with tempfile.TemporaryDirectory() as folder:
            store = EventStore(Path(folder) / 'test.db')
            with closing(sqlite3.connect(store.database_path)) as connection:
                with self.assertRaisesRegex(ValueError, 'requires_dry_run'):
                    optimizer.validate(connection)

    def test_refuses_unknown_schema(self):
        with closing(sqlite3.connect(':memory:')) as connection:
            connection.execute('PRAGMA user_version=5')
            with self.assertRaisesRegex(ValueError, 'requires_hml_schema_7'):
                optimizer.validate(connection)

    def test_validation_works_without_write_access(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'test.db'
            EventStore(path, database_mode='dry_run')
            before = path.read_bytes()
            with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as connection:
                connection.execute('PRAGMA query_only=ON')
                optimizer.validate(connection)
            self.assertEqual(path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
