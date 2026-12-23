from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts.database import rehearse_alertad_v1 as model
from services.alertad_v1.src.alertad.persistence import EventStore


class SqlModelCursor:
    """Transport double: stores SQL parameters, verifies reads and can corrupt a response."""
    def __init__(self, corrupt=False):
        self.rows = {name: [] for name in ('state',) + tuple(model.COLUMNS)}
        self.result = []
        self.corrupt = corrupt

    def execute(self, sql, parameters=()):
        if sql.startswith('INSERT INTO operacional.alertad_v1_state'):
            self.rows['state'].append((1, 7, parameters[0]))
            self.result = [(7, parameters[0])]
        elif sql.startswith('INSERT INTO operacional.alertad_v1_'):
            name = sql.split('alertad_v1_', 1)[1].split()[0]
            self.rows[name].append(tuple(parameters))
            self.result = [tuple(parameters) if not self.corrupt else tuple(parameters[:-1])]
        elif sql.startswith('SELECT count(*)'):
            name = sql.split('alertad_v1_', 1)[1]
            self.result = [(len(self.rows[name]),)]
        elif sql.startswith('SELECT '):
            name = sql.split('FROM operacional.alertad_v1_', 1)[1].split()[0]
            self.result = sorted(self.rows[name], key=lambda row: row[0])
        else:
            raise AssertionError('Unexpected SQL statement')

    def fetchone(self):
        return self.result[0] if self.result else None

    def fetchall(self):
        return list(self.result)


class RehearsalConnection:
    def __init__(self, database, *, corrupt=False, identity=None):
        self.model = SqlModelCursor(corrupt)
        self.database = database
        self.identity = identity or (database, 'sentinel_collector', 5433)
        self.rollbacks = 0
        self.closed = False

    def cursor(self):
        connection = self
        class Cursor:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def execute(self, sql, parameters=()):
                if sql.startswith('SELECT current_database()'):
                    connection.model.result = [connection.identity]
                elif sql.startswith('SET LOCAL '):
                    pass
                else:
                    connection.model.execute(sql, parameters)
            def fetchone(self): return connection.model.fetchone()
            def fetchall(self): return connection.model.fetchall()
        return Cursor()

    def rollback(self):
        self.rollbacks += 1
        self.model.rows = {key: [] for key in self.model.rows}

    def close(self): self.closed = True


class V1ModelTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / 'source.db'
        EventStore(self.path)

    def populated(self):
        with closing(sqlite3.connect(self.path)) as db:
            columns = model.COLUMNS['events']
            row = [None if not required and not pk else (1 if kind == 'INTEGER' else ' Private Évent\n')
                   for _, kind, required, default, pk in columns]
            row[0] = 'event-A'
            row[8] = '["  preserve spacing  "]'
            row[19] = ' private message '
            row[29] = 2
            db.execute('INSERT INTO events VALUES (' + ','.join('?' for _ in row) + ')', row)
            db.execute("INSERT INTO event_identity_aliases VALUES ('alias-A','event-A',2)")
            db.execute("INSERT INTO deliveries VALUES ('event-A','teams','sent',6,' private error ',"
                       "'2026-12-23T15:00:00-03:00','2026-12-24T00:00:00Z','uncertain','private-token')")
            db.execute("INSERT INTO collection_checkpoints VALUES (' source ', ' private bookmark ',"
                       "'2026-12-23T00:00:00Z',' generation ',1234)")
            db.execute("INSERT INTO operational_occurrences VALUES (99,'category','component','reason',"
                       "'fingerprint','at',NULL,NULL,'created')")
            db.execute('DELETE FROM operational_occurrences')
            db.commit()
        return model.read_source(self.path)

    def test_actual_schema7_empty_roundtrip(self):
        before = self.path.read_bytes()
        bundle = model.read_source(self.path)
        self.assertEqual(len(bundle['tables']), 12)
        self.assertEqual(bundle['occurrence_highwater'], 0)
        self.assertEqual(before, self.path.read_bytes())
        cursor = SqlModelCursor()
        model.exercise(cursor, bundle)
        self.assertEqual(cursor.rows['state'], [(1, 7, 0)])

    def test_populated_roundtrip_preserves_tokens_bookmarks_and_deleted_highwater(self):
        bundle = self.populated()
        before = self.path.read_bytes()
        self.assertEqual(bundle['occurrence_highwater'], 99)
        self.assertEqual(bundle['tables']['deliveries'][0][-1], 'private-token')
        cursor = SqlModelCursor()
        model.exercise(cursor, bundle)
        for table in model.COLUMNS:
            self.assertEqual(cursor.rows[table], [tuple(row) for row in bundle['tables'][table]])
        self.assertEqual(before, self.path.read_bytes())
        summary = json.dumps(model.summary(bundle))
        for secret in ('event-A','private-token','Private',' private bookmark ','uncertain','source.db'):
            self.assertNotIn(secret, summary)

    def test_claim_is_not_reset_and_sent_is_not_requeued(self):
        bundle = self.populated()
        self.assertEqual(model.summary(bundle)['entregas_por_estado'], {'pending': 0, 'sent': 1, 'failed': 0})
        row = bundle['tables']['deliveries'][0]
        self.assertEqual((row[3], row[4], row[8], row[9]), ('sent', 6, 'uncertain', 'private-token'))

    def test_returning_mismatch_blocks_success(self):
        with self.assertRaises(model.ModelError):
            model.exercise(SqlModelCursor(corrupt=True), self.populated())

    def test_nonempty_destination_refused(self):
        cursor = SqlModelCursor()
        cursor.rows['events'].append(('already-present',))
        with self.assertRaises(model.ModelError):
            model.exercise(cursor, self.populated())

    def test_missing_source_not_created(self):
        missing = self.root / 'absent.db'
        with self.assertRaises(model.ModelError):
            model.read_source(missing)
        self.assertFalse(missing.exists())

    def test_schema_drift_or_unknown_table_refused(self):
        for statement in ('ALTER TABLE events ADD COLUMN unexpected TEXT',
                          'CREATE TABLE extra(value TEXT)'):
            with self.subTest(statement=statement):
                path = self.root / ('drift' + str(len(statement)) + '.db')
                EventStore(path)
                with closing(sqlite3.connect(path)) as db:
                    db.execute(statement)
                    db.commit()
                with self.assertRaises(model.ModelError):
                    model.read_source(path)

    def test_bad_schema_mode_or_links_refused(self):
        bundle = self.populated()
        changed = deepcopy(bundle)
        changed['tables']['runtime_metadata'][0][2] = 'unrecognized'
        with self.assertRaises(model.ModelError): model.validate(changed)
        changed = deepcopy(bundle)
        changed['tables']['deliveries'][0][1] = 'orphan-event'
        with self.assertRaises(model.ModelError): model.validate(changed)
        changed = deepcopy(bundle)
        changed['occurrence_highwater'] = -1
        with self.assertRaises(model.ModelError): model.validate(changed)

    def test_scalar_and_primary_key_incompatibilities_refused_without_normalizing(self):
        for value in ('NUL\x00text', True, None):
            changed = self.populated_copy()
            changed['tables']['events'][0][1] = value
            with self.assertRaises(model.ModelError): model.validate(changed)

    def populated_copy(self):
        return deepcopy(getattr(self, '_bundle', None) or self._seed())

    def _seed(self):
        self._bundle = self.populated()
        return self._bundle

    def test_wal_snapshot_reads_committed_values(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute("INSERT INTO collection_checkpoints VALUES ('source','value','date','generation',7)")
            db.commit()
            bundle = model.read_source(self.path)
            self.assertEqual(bundle['tables']['collection_checkpoints'][0][2], 'value')

    def test_freeze_private_copy_immutable_on_second_write(self):
        bundle = self.populated()
        target = self.root / 'frozen.json'
        with patch.object(model, 'configured_source', return_value=self.path):
            result = model.freeze(target)
            self.assertTrue(result['copia_integral_relegida_confere'])
            self.assertEqual(model.read_bundle(target), bundle)
            with self.assertRaises(FileExistsError): model.freeze(target)

    def test_production_database_rejected_before_credentials(self):
        for database in ('sentinel', 'postgres', 'aegis', 'sentinel_alertad_v1_rehearsal_invalid'):
            with self.assertRaises(model.ModelError):
                model.rehearse(database, self.root / 'not-read.json')

    def test_authorizer_denies_mutation(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.set_authorizer(model.authorize)
            for sql in ('DELETE FROM events', 'PRAGMA journal_mode=WAL', 'ATTACH DATABASE ":memory:" AS other'):
                with self.assertRaises(sqlite3.DatabaseError): db.execute(sql)

    def test_sql_transport_success_and_failure_always_rollback_and_close(self):
        database = 'sentinel_alertad_v1_rehearsal_20261223_180000_001'
        bundle = self.populated()
        target = self.root / 'frozen.json'
        target.write_text(json.dumps(bundle))
        for corrupt in (False, True):
            with self.subTest(corrupt=corrupt):
                connection = RehearsalConnection(database, corrupt=corrupt)
                connect = Mock(return_value=connection)
                with patch('scripts.database.postgresql_backup.runtime_guard'), \
                        patch('services.operational_postgres_credentials.read_collector_password', return_value='synthetic'), \
                        patch.dict(sys.modules, {'psycopg': SimpleNamespace(connect=connect)}):
                    if corrupt:
                        with self.assertRaises(model.ModelError): model.rehearse(database, target)
                    else:
                        report = model.rehearse(database, target)
                        self.assertTrue(report['rollback_confirmado'])
                        self.assertFalse(report['commit_dados_executado'])
                    self.assertFalse(connect.call_args.kwargs['autocommit'])
                self.assertTrue(connection.closed)
                self.assertGreaterEqual(connection.rollbacks, 1)
                self.assertTrue(all(not rows for rows in connection.model.rows.values()))

    def test_sql_transport_rejects_wrong_connection_identity(self):
        database = 'sentinel_alertad_v1_rehearsal_20261223_180000_001'
        target = self.root / 'frozen.json'
        target.write_text(json.dumps(self.populated()))
        connection = RehearsalConnection(database, identity=('sentinel', 'sentinel_collector', 5433))
        with patch('scripts.database.postgresql_backup.runtime_guard'), \
                patch('services.operational_postgres_credentials.read_collector_password', return_value='synthetic'), \
                patch.dict(sys.modules, {'psycopg': SimpleNamespace(connect=Mock(return_value=connection))}):
            with self.assertRaises(model.ModelError): model.rehearse(database, target)
        self.assertTrue(connection.closed)
        self.assertTrue(all(not rows for rows in connection.model.rows.values()))


if __name__ == '__main__':
    unittest.main()
