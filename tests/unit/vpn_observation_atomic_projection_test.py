"""Exercise the real repository, projection and mirror writer in one modeled transaction."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts.database import capture_fortimanager_vpns as capture
from scripts.database import sync_fortimanager_vpns as sync
from scripts.database.import_fortimanager_vpns import build_catalog
from services import vpn_observation_repository as repository
from services.regional_structure_repository import READ_SQL as REGIONAL_SQL
from services import vpn_observation_write_guard as guard
from tests.unit.fortimanager_vpn_sync_test import SyncCursor
from tests.unit.vpn_observation_repository_test import Model, Cursor as NativeCursor
from tests.unit.vpn_observation_source_test import group, record, NOW


class CombinedCursor(SyncCursor):
    def __init__(self, db, read_only):
        super().__init__(db.initial_catalog)
        self.native = NativeCursor(db.native, read_only)
        self.regions = list(db.regions['regionais'])
        self.marker, self.rows = deepcopy(db.marker), deepcopy(db.rows)
        self.db, self.use_native = db, False

    def execute(self, sql, params=None):
        self.use_native = False
        if sql in (REGIONAL_SQL, REGIONAL_SQL + ' FOR SHARE'):
            self.statements.append((sql, params))
            self.answer = [(1, 12, deepcopy(self.db.regions))]
            return
        if sql == guard.TABLE_SQL:
            self.answer = [(True,)]
            return
        if sql == guard.PRIMARY_SQL:
            self.answer = [(self.native.row is not None,)]
            return
        if sql.startswith('SELECT current_database()') or 'operacional.vpn_observation_runtime' in sql:
            self.use_native = True
            self.native.execute(sql, params)
            return
        if self.db.fail_mirror and sql.startswith('INSERT INTO operacional.' + sync.DATA_TABLE):
            raise RuntimeError('PRIVATE_DRIVER_ERROR')
        super().execute(sql, params)

    def fetchone(self):
        return self.native.fetchone() if self.use_native else super().fetchone()

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class Database:
    def __init__(self):
        self.native = Model()
        self.regions = {'regionais': {'REG_PRIVATE': {'servidores': [], 'links': []}}}
        self.payload = group([record(), record(tunel='UNBOUND', regional='SEM_REGIONAL')])
        older = deepcopy(self.payload)
        for row in older['records']:
            row['coletado_em'] = (NOW - timedelta(minutes=2)).isoformat()
        self.initial_catalog = build_catalog(capture.encode(capture.capture(
            capture.encode({'groups': {'vpns': older}}), capture.encode(self.regions))))
        self.marker = None
        self.rows = [(*row, True) for row in self.initial_catalog.rows[sync.DATA_TABLE]]
        self.fail_mirror = self.fail_commit = False
        self.last = None

    @contextmanager
    def connection(self, *, read_only):
        cursor = self.last = CombinedCursor(self, read_only)
        yield cursor
        if self.fail_commit:
            raise RuntimeError('PRIVATE_COMMIT_ERROR')
        self.native.row = deepcopy(cursor.native.row)
        self.marker, self.rows = deepcopy(cursor.marker), deepcopy(cursor.rows)

    def state(self):
        return deepcopy((self.native.row, self.marker, self.rows, self.regions))


class VPNObservationAtomicProjectionTest(unittest.TestCase):
    def setUp(self):
        self.db = Database()
        self.repo = repository.VPNObservationRepository(connection_factory=self.db.connection)

    def initialize(self, verify=lambda: True):
        return self.repo.initialize(self.db.payload, verify_source=verify)

    def test_initialize_updates_raw_group_and_mirror_preserving_unbound_and_initial_source(self):
        initial = deepcopy(self.db.initial_catalog.rows[sync.SOURCE_TABLE])
        saved = self.initialize()
        self.assertEqual(saved.revision, 1)
        self.assertEqual(self.db.native.row[2], self.db.payload)
        self.assertIsNotNone(self.db.marker)
        self.assertEqual(self.db.initial_catalog.rows[sync.SOURCE_TABLE], initial)
        pending = next(row for row in self.db.rows if row[4] == 'UNBOUND')
        self.assertIsNone(pending[5])
        self.assertEqual(pending[7], 'ausente')
        statements = self.db.last.statements
        self.assertIn((REGIONAL_SQL + ' FOR SHARE', None), statements)
        self.assertFalse(any(sql.startswith(('INSERT ', 'UPDATE ', 'DELETE ')) and
            ('operacional.regionais ' in sql or 'operacional.vpns ' in sql or
             sync.SOURCE_TABLE in sql) for sql, _ in statements))
        self.assertFalse(any('PRIVATE' in sql for sql, _ in statements))

    def test_projection_source_verification_and_commit_failures_rollback_both(self):
        for failure in ('mirror', 'verification', 'commit'):
            with self.subTest(failure=failure):
                self.db = Database()
                self.repo = repository.VPNObservationRepository(connection_factory=self.db.connection)
                before = self.db.state()
                self.db.fail_mirror = failure == 'mirror'
                self.db.fail_commit = failure == 'commit'
                with self.assertRaises(repository.VPNObservationError) as error:
                    self.initialize(verify=lambda: failure != 'verification')
                self.assertEqual(self.db.state(), before)
                self.assertNotIn('PRIVATE', str(error.exception))

    def test_real_save_retires_removed_tunnel_without_forcing_offline(self):
        self.initialize()
        data = group([record(coletado_em=(NOW - timedelta(seconds=1)).isoformat(), status='offline')])
        saved = self.repo.save(data, expected_revision=1)
        self.assertEqual(saved.revision, 2)
        pending = next(row for row in self.db.rows if row[4] == 'UNBOUND')
        self.assertFalse(pending[-1])
        self.assertEqual(pending[9], 'online')
        self.assertEqual(len(self.db.rows), 2)

    def test_read_validates_raw_group_normalized_rows_and_marker_in_one_readonly_snapshot(self):
        self.initialize()
        self.assertEqual(self.repo.read_validated().payload, self.db.payload)
        baseline = self.db.state()
        for mutation in ('marker', 'status', 'capture', 'missing'):
            with self.subTest(mutation=mutation):
                self.db.native.row, self.db.marker, self.db.rows, self.db.regions = deepcopy(baseline)
                if mutation == 'marker':
                    self.db.marker = (*self.db.marker[:3], '0' * 64, self.db.marker[4])
                elif mutation == 'status':
                    row = self.db.rows[0]
                    self.db.rows[0] = (*row[:9], 'offline', *row[10:])
                elif mutation == 'capture':
                    row = self.db.rows[0]
                    self.db.rows[0] = (*row[:14], row[14] - timedelta(seconds=1), row[15])
                else:
                    self.db.rows.pop()
                with self.assertRaises(repository.VPNObservationError):
                    self.repo.read_validated()

    def test_missing_regional_or_mirror_conflict_cannot_commit_raw_group(self):
        before = self.db.state()
        self.db.regions = {'regionais': {}}
        with self.assertRaises(repository.VPNObservationError):
            self.initialize()
        self.assertIsNone(self.db.native.row)
        self.assertEqual(self.db.rows, before[2])
        self.db = Database()
        self.repo = repository.VPNObservationRepository(connection_factory=self.db.connection)
        # Equal collection time with a contradictory mirror status is not bootstrap permission.
        self.db.rows = [(*row[:9], 'offline', NOW - timedelta(seconds=30), *row[11:]) for row in self.db.rows]
        before = self.db.state()
        with self.assertRaises(repository.VPNObservationError):
            self.initialize()
        self.assertEqual(self.db.state(), before)

    def test_legacy_writer_rejected_after_initialization_before_mirror_locks_or_updates(self):
        from scripts.database import import_fortimanager_vpns as importer
        self.initialize()
        for writer in (importer.write_catalog, sync.write_catalog):
            cursor = CombinedCursor(self.db, False)
            with self.assertRaises(guard.VPNWriteBlocked):
                writer(cursor, self.db.initial_catalog)
            self.assertFalse(any(sql.startswith(('INSERT ', 'UPDATE ', 'LOCK TABLE '))
                                 for sql, _ in cursor.statements))

    def test_real_rehearsal_initializes_both_in_transaction_then_rolls_back(self):
        from scripts.database import migrate_vpn_observation as migration
        from tests.unit.vpn_observation_migration_test import DATABASE
        self.db.native.identity = (DATABASE, 'sentinel_collector', 5433)
        connections = []
        class RollbackConnection:
            autocommit = False
            def __init__(inner, *, read_only):
                inner.cursor_instance = CombinedCursor(self.db, read_only)
                inner.rolled_back = inner.closed = False
                connections.append(inner)
            def cursor(inner):
                return inner.cursor_instance
            def rollback(inner):
                inner.rolled_back = True
            def close(inner):
                inner.closed = True
        repo = migration.rehearsal_repository(DATABASE, connection_factory=RollbackConnection)
        before = self.db.state()
        digest = migration.source.simulate(self.db.payload, now=NOW)['digest_carga']
        # Fingerprint reads unchanged model state; the actual write path and final
        # projection readback run unmocked through the rollback-only connection.
        with patch.object(migration, 'read_bundle', return_value=self.db.payload), patch.object(
                migration, 'fingerprint', side_effect=lambda _repo: repr(self.db.state())):
            report = migration.rehearse(repo, Path('not-opened'), digest)
        self.assertTrue(report['projecao_normalizada_conferida'])
        self.assertTrue(report['rollback_confirmado'])
        self.assertEqual(self.db.state(), before)
        self.assertTrue(all(conn.rolled_back and conn.closed for conn in connections))
        writing = [conn for conn in connections if conn.cursor_instance.native.row is not None]
        self.assertEqual(len(writing), 1)
        self.assertIsNotNone(writing[0].cursor_instance.marker)


class VPNWriteGuardTest(unittest.TestCase):
    def test_unknown_state_or_repeatable_read_cannot_authorize_legacy_write(self):
        from unittest.mock import Mock
        for results in ((('repeatable read',),), (('read committed',), None),
                        (('read committed',), (True,), (True,)),
                        (('read committed',), (True,), (1,))):
            cursor = Mock()
            cursor.fetchone.side_effect = results
            with self.assertRaises(guard.VPNWriteBlocked):
                guard.require_legacy_vpn_writer(cursor)
        for results in ((('read committed',), (False,)), (('read committed',), (True,), (False,))):
            cursor = Mock()
            cursor.fetchone.side_effect = results
            guard.require_legacy_vpn_writer(cursor)


if __name__ == '__main__':
    unittest.main()
