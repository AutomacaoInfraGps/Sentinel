import unittest

from services import server_observation_write_guard as guard
from scripts.database import import_server_connectivity as importer
from scripts.database import sync_server_connectivity as sync
from tests.unit.server_connectivity_import_test import Cursor, connection, catalog


class GuardCursor(Cursor):
    def __init__(self, *, table=True, primary=True):
        super().__init__()
        self.table, self.primary = table, primary

    def execute(self, sql, params=None):
        if sql in (guard.TABLE_SQL, guard.PRIMARY_SQL):
            self.statements.append((sql, params))
            self.answer = [(self.table if sql == guard.TABLE_SQL else self.primary,)]
        else:
            super().execute(sql, params)


class ServerObservationWriteGuardTest(unittest.TestCase):
    def test_guard_allows_old_schema_or_empty_authority_but_blocks_initialized_authority(self):
        for table, primary in ((False, False), (True, False)):
            guard.require_legacy_writer(GuardCursor(table=table, primary=primary))
        cursor = GuardCursor()
        with self.assertRaises(guard.ServerObservationWriteBlocked):
            guard.require_legacy_writer(cursor)
        self.assertFalse(any(sql.startswith(('INSERT ', 'UPDATE ', 'LOCK TABLE')) for sql, _ in cursor.statements))

    def test_import_and_sync_both_block_before_mutations_even_without_application_flags(self):
        for writer in (importer.write_catalog, sync.write_catalog):
            cursor = GuardCursor()
            conn, _ = connection(cursor)
            with self.assertRaises(guard.ServerObservationWriteBlocked):
                writer(conn, catalog())
            self.assertFalse(any(sql.startswith(('INSERT ', 'UPDATE ', 'LOCK TABLE')) for sql, _ in cursor.statements))

    def test_busy_lock_and_non_boolean_results_fail_closed(self):
        cursor = GuardCursor(table=False, primary=False)
        cursor.locked = False
        with self.assertRaises(guard.ServerObservationWriteBlocked):
            guard.require_legacy_writer(cursor)
        for table, primary in ((0, False), (True, 0), (None, False), (True, None)):
            with self.assertRaises(guard.ServerObservationWriteBlocked):
                guard.require_legacy_writer(GuardCursor(table=table, primary=primary))

    def test_shared_lock_is_the_existing_connectivity_lock(self):
        self.assertIn(str(importer.LOCK[0]), guard.LOCK_SQL)
        self.assertIn(',' + str(importer.LOCK[1]) + ')', guard.LOCK_SQL)
