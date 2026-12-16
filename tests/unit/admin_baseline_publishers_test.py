import json
from dataclasses import replace
from unittest.mock import MagicMock, patch
import unittest

from services import admin_baseline_storage as storage
from services import admin_baseline_write_guard as guard
from services.admin_baseline_repository import AdminBaselineError
from tests.unit import admin_baseline_storage_test as fixtures
from tests.unit.operational_admin_shadow_test import files, sources, connection, NOW, ZONE
from services import operational_admins as publisher
from scripts.database import import_admin_catalog as bootstrap


class BaselineCaptureTest(unittest.TestCase):
    setUp = fixtures.AdminBaselineStorageTest.setUp
    configure = fixtures.AdminBaselineStorageTest.configure

    def test_legacy_capture_preserves_raw_bytes_without_sql(self):
        raw = b'{"device": ["account"]}\n'
        self.source.write_bytes(raw)
        capture = storage.capture_baseline_source(self.source)
        self.assertEqual(capture.content, raw)
        self.assertIsNone(capture.revision)
        self.assertTrue(storage.baseline_source_unchanged(capture))
        self.factory.assert_not_called()

    def test_sql_capture_works_without_json_and_detects_same_payload_new_revision(self):
        self.configure()
        capture = storage.capture_baseline_source(self.source)
        self.assertEqual(json.loads(capture.content), self.repo.read().payload)
        self.assertNotIn('PRIVATE', repr(capture))
        self.assertTrue(storage.baseline_source_unchanged(capture))
        self.repo.save(self.repo.read().payload, expected_revision=capture.revision)
        self.assertFalse(storage.baseline_source_unchanged(capture))
        self.assertFalse(self.source.exists())

    def test_sql_failure_or_partial_flags_never_reads_local_baseline(self):
        self.source.write_text('{"local": ["never"]}')
        self.configure()
        with patch.object(self.repo, 'read', side_effect=AdminBaselineError()):
            with self.assertRaises(AdminBaselineError):
                storage.capture_baseline_source(self.source)
        self.config.unlink()
        with self.assertRaises(AdminBaselineError):
            storage.capture_baseline_source(self.source)

    def test_publisher_reads_sql_revision_without_baseline_json(self):
        files(self.root)
        self.configure()
        values = sources()
        self.repo.save(values[1], expected_revision=1)
        self.source.unlink()
        with patch.object(publisher, 'PROJECT_ROOT', self.root):
            first = publisher.read_current_snapshot(ZONE, NOW)
            self.assertEqual(first.baseline_source.revision, 2)
            self.assertEqual(first.catalog.approved,
                             (('BASELINE_ONLY', 'KEEP_PRIVATE'), ('FGT_TEST', 'APPROVED_PRIVATE')))
            self.repo.save(values[1], expected_revision=2)
            second = publisher.read_current_snapshot(ZONE, NOW)
            self.assertNotEqual(first.digest, second.digest)
            with self.assertRaises(publisher.SnapshotError):
                publisher.verify_current(first)
            receipt = self.root / 'receipt.json'
            publisher.save_admin_publication(second, receipt)
            self.assertEqual(publisher.load_admin_publication(receipt).digest, second.digest)
        self.assertFalse(self.source.exists())

    def test_publisher_refuses_baseline_changed_during_capture(self):
        files(self.root)
        self.configure()
        with patch.object(publisher, 'PROJECT_ROOT', self.root), \
                patch.object(publisher, 'baseline_source_unchanged', return_value=False):
            with self.assertRaises(publisher.SnapshotError):
                publisher.read_current_snapshot(ZONE, NOW)

    def test_initialized_empty_sql_baseline_is_not_repopulated_from_observations(self):
        files(self.root)
        self.configure()
        self.repo.save({}, expected_revision=1)
        self.source.unlink()
        with patch.object(publisher, 'PROJECT_ROOT', self.root):
            snap = publisher.read_current_snapshot(ZONE, NOW)
            publisher.verify_current(snap)
        self.assertEqual(snap.catalog.approved, ())
        self.assertTrue(snap.catalog.observed)
        self.assertEqual({row[0] for row in snap.catalog.devices if row[6]}, set())
        self.assertEqual(self.repo.read().payload, {})

    def test_empty_legacy_baseline_still_blocks_capture(self):
        files(self.root)
        self.source.write_text('{}')
        with patch.object(publisher, 'PROJECT_ROOT', self.root), self.assertRaises(ValueError):
            publisher.read_current_snapshot(ZONE, NOW)


class BaselineWriteGuardTest(unittest.TestCase):
    def test_missing_table_and_empty_authority_allow_legacy_but_initialized_blocks(self):
        for responses, allowed in (([(False,)], True), ([(True,), (False,)], True),
                                   ([(True,), (True,)], False), ([(None,)], False),
                                   ([(True,), None], False)):
            cursor = MagicMock()
            cursor.fetchone.side_effect = responses
            if allowed:
                guard.require_legacy_baseline_writer(cursor)
            else:
                with self.assertRaises(AdminBaselineError):
                    guard.require_legacy_baseline_writer(cursor)
            self.assertFalse(any(c.args[0].startswith(('INSERT', 'UPDATE', 'DELETE', 'LOCK'))
                                 for c in cursor.execute.call_args_list))

    def test_lock_failure_is_sanitized(self):
        cursor = MagicMock()
        cursor.fetchone.return_value = (False,)
        with self.assertRaises(AdminBaselineError) as error:
            guard.lock_baseline_writes(cursor)
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(cursor.execute.call_args.args[1], bootstrap.BOOTSTRAP_LOCK)

    def test_authority_writes_lock_before_insert_or_update_and_failure_aborts(self):
        from tests.unit.admin_baseline_repository_test import Model
        from services.admin_baseline_repository import AdminBaselineRepository
        model = Model()
        repo = AdminBaselineRepository(connection_factory=model.connection)
        with patch.object(guard, 'lock_baseline_writes', side_effect=AdminBaselineError('conflito')):
            with self.assertRaises(AdminBaselineError):
                repo.initialize({'device': ['account']})
        self.assertIsNone(model.row)
        self.assertFalse(any(sql.startswith('INSERT') for sql in model.sql))
        model.sql.clear()
        repo.initialize({'device': ['account']})
        repo.save({'device': []}, expected_revision=1)
        lock_positions = [i for i, sql in enumerate(model.sql)
                          if sql == 'SELECT pg_try_advisory_xact_lock(%s,%s)']
        write_positions = [i for i, sql in enumerate(model.sql)
                           if sql.startswith(('INSERT INTO operacional.admin_baseline_runtime',
                                              'UPDATE operacional.admin_baseline_runtime'))]
        self.assertEqual(len(lock_positions), 2)
        self.assertTrue(all(lock < write for lock, write in zip(lock_positions, write_positions)))

    def test_both_legacy_writers_block_before_table_locks_or_any_write(self):
        from tests.unit.operational_admin_shadow_test import snapshot
        from pathlib import Path
        snap = snapshot(Path('synthetic'))
        for writer in (lambda conn: publisher.write_admin_snapshot(conn, snap),
                       lambda conn: bootstrap.write_admin_catalog(conn, snap.catalog)):
            conn, cursor = connection(snap)
            cursor.fetchone.side_effect = [('sentinel', 'sentinel_collector', 5433),
                                           (True,), (True,), (True,)]
            with self.assertRaises(ValueError):
                writer(conn)
            statements = [c.args[0] for c in cursor.execute.call_args_list]
            self.assertFalse(any(s.startswith(('LOCK TABLE', 'INSERT', 'UPDATE', 'DELETE'))
                                 for s in statements))
            self.assertIn(guard.PRIMARY_SQL, statements)

    def primary_snapshot(self):
        from tests.unit.operational_admin_shadow_test import snapshot
        from services.admin_baseline_projection import baseline_bytes
        from pathlib import Path
        snap = snapshot(Path('synthetic'))
        baseline = sources()[1]
        capture = storage.BaselineSource(baseline_bytes(baseline), 3, Path('synthetic/baseline.json'))
        return replace(snap, baseline_source=capture), baseline

    def test_current_primary_capture_can_publish_without_using_legacy_guard(self):
        snap, baseline = self.primary_snapshot()
        conn, cursor = connection(snap)
        cursor.fetchone.side_effect = [('sentinel', 'sentinel_collector', 5433), (True,),
                                       (1, 3, baseline), (ZONE, snap.catalog.published_at, snap.catalog.hashes[0]), None]
        self.assertEqual(publisher.write_admin_snapshot(conn, snap, validate_source=lambda _: None), 'sincronizado')
        statements = [c.args[0] for c in cursor.execute.call_args_list]
        self.assertNotIn(guard.PRIMARY_SQL, statements)
        self.assertTrue(statements[-1].startswith('INSERT INTO operacional.sincronizacoes_monitor_admins'))
        self.assertFalse(any(sql.startswith('UPDATE operacional.admin_baseline_runtime') for sql in statements))

    def test_stale_revision_payload_or_catalog_blocks_primary_publisher_before_writes(self):
        snap, baseline = self.primary_snapshot()
        changed = dict(baseline, FGT_TEST=['different'])
        for revision, payload, catalog in ((4, baseline, snap.catalog), (3, changed, snap.catalog),
                                           (3, baseline, replace(snap.catalog, approved=()))):
            conn, cursor = connection(snap)
            cursor.fetchone.side_effect = [('sentinel', 'sentinel_collector', 5433), (True,),
                                           (1, revision, payload)]
            with self.assertRaises(publisher.SnapshotError):
                publisher.write_admin_snapshot(conn, replace(snap, catalog=catalog), validate_source=lambda _: None)
            self.assertFalse(any(c.args[0].startswith(('INSERT', 'UPDATE', 'LOCK TABLE'))
                                 for c in cursor.execute.call_args_list))


if __name__ == '__main__':
    unittest.main()
