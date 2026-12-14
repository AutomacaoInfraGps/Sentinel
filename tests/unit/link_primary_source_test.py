"""SQL authority link reads, using synthetic cursors and no operational files/vault."""

from contextlib import ExitStack
from copy import deepcopy
from datetime import timedelta, timezone
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from services import link_reader as reader, regional_structure_storage as storage
from services import operational_postgres
from services.operational_link_postgres import prepare_link_snapshot, _row_digest
from services.regional_structure_repository import READ_SQL
from tests.unit import operational_link_postgres_audit_test as fixtures
from tests.unit import link_reader_test as reader_fixtures


class LinkPrimarySourceTest(unittest.TestCase):
    def setUp(self):
        self.current = fixtures.payload([fixtures.record(password={'credential_ref': 'synthetic/ref'})])
        self.now = fixtures.NOW
        self.publication = prepare_link_snapshot(self.current, self.now)
        self.rows = [(*row, True) for row in self.publication.rows]
        self.markers = [(*row[:2], row[22], _row_digest(row)) for row in self.publication.rows]
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for context in (
            patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}),
            patch.object(storage, 'enabled', return_value=True),
            patch.object(reader, '_now', return_value=self.now),
            patch.object(reader, 'load_link_publication', side_effect=AssertionError('No checkpoint')),
            patch.object(Path, 'read_bytes', side_effect=AssertionError('No catalog file')),
            patch('core.secret_store.JsonSecretStore', side_effect=AssertionError('No vault')),
            patch.object(operational_postgres, '_identity'),
        ):
            self.stack.enter_context(context)

    def prepare(self, *, current=None, rows=None, markers=None):
        return reader.prepare_primary_snapshot(self.current if current is None else current,
                                               self.rows if rows is None else rows,
                                               self.markers if markers is None else markers, self.now)

    def connection(self, authority=None):
        conn = MagicMock()
        conn.__enter__.return_value = conn
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (1, 9, self.current) if authority is None else authority
        cursor.fetchall.side_effect = [self.rows, self.markers]
        return conn, cursor

    def fetch(self, conn):
        with patch.object(operational_postgres, 'connect_collector', return_value=conn) as connect:
            result = reader.fetch_snapshot()
        connect.assert_called_once_with(read_only=True)
        return result

    def test_same_snapshot_reads_authority_rows_and_markers_without_artifacts(self):
        conn, cursor = self.connection()
        self.assertEqual(self.fetch(conn), self.prepare())
        conn.cursor.assert_called_once_with()
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(statements[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        self.assertEqual(sum(sql.startswith('SET TRANSACTION') for sql in statements), 1)
        self.assertLess(statements.index(READ_SQL), next(i for i, sql in enumerate(statements)
                                                       if 'FROM operacional.links_internet' in sql))
        self.assertTrue(all(sql.startswith(('SELECT ', 'SET ')) for sql in statements))
        conn.commit.assert_not_called()
        self.assertNotIn('credential_ref', repr(self.prepare()))

    def test_newer_sql_observation_is_accepted_only_with_matching_marker(self):
        newer = deepcopy(self.current)
        newer['regionais']['REG_A']['links_internet_auto'][0].update(
            status='offline', packet_loss_percent=100, coletado_em='2026-12-08T13:30:00Z')
        observation = prepare_link_snapshot(newer, self.now).rows[0]
        rows = [(*observation, True)]
        markers = [(*observation[:2], observation[22], _row_digest(observation))]
        result = self.prepare(rows=rows, markers=markers)
        self.assertEqual(result[observation[:2]]['status'], 'offline')
        self.assertEqual(result[observation[:2]]['coletado_em'], observation[22])
        with self.assertRaises(reader.LinkReadError):
            self.prepare(rows=rows)

    def test_sql_session_offsets_do_not_change_utc_evidence_hash(self):
        for hours in (-3, 5.75):
            offset = timezone(timedelta(hours=hours))
            row = list(self.publication.rows[0])
            row[21] = row[21].astimezone(offset)
            row[22] = row[22].astimezone(offset)
            markers = [(*row[:2], row[22], self.markers[0][3])]
            with self.subTest(hours=hours):
                selected = self.prepare(rows=[(*row, True)], markers=markers)
                self.assertEqual(selected, self.prepare())
                self.assertEqual(selected[row[0], row[1]]['coletado_em'].utcoffset(), timedelta(0))
                self.assertEqual(row[22].utcoffset(), timedelta(hours=hours))
                changed = list(row)
                changed[21] = changed[22] = row[22] + timedelta(seconds=1)
                with self.assertRaises(reader.LinkReadError):
                    self.prepare(rows=[(*changed, True)], markers=markers)

    def test_missing_markers_records_presence_or_duplicate_rows_fail_closed(self):
        for rows, markers in (([], self.markers), (self.rows, []),
                              ([(*self.publication.rows[0], False)], self.markers),
                              (self.rows * 2, self.markers), (self.rows, self.markers * 2)):
            with self.subTest(rows=len(rows), markers=len(markers)), self.assertRaises(reader.LinkReadError):
                self.prepare(rows=rows, markers=markers)

    def test_newer_source_changed_binding_active_and_same_time_conflict_are_rejected(self):
        for index, value in ((4, '192.0.2.99'), (13, False), (12, 'offline'),
                             (22, self.publication.rows[0][22] - timedelta(minutes=1))):
            row = list(self.publication.rows[0])
            row[index] = value
            markers = [(*row[:2], row[22], _row_digest(row))]
            with self.subTest(index=index), self.assertRaises(reader.LinkReadError):
                self.prepare(rows=[(*row, True)], markers=markers)

    def test_canonical_builder_rejects_invalid_newer_sql_evidence(self):
        row = list(self.publication.rows[0])
        row[21] = row[22] = row[22] + timedelta(minutes=1)
        row[15] = 'invalid_mode'
        with self.assertRaises(reader.LinkReadError):
            self.prepare(rows=[(*row, True)], markers=[(*row[:2], row[22], _row_digest(row))])

    def test_future_observation_never_becomes_current(self):
        row = list(self.publication.rows[0])
        row[21] = row[22] = self.now + timedelta(minutes=1)
        with self.assertRaises(reader.LinkReadError):
            self.prepare(rows=[(*row, True)], markers=[(*row[:2], row[22], _row_digest(row))])

    def test_empty_manual_or_unconfirmed_authority_never_adopts_sql_history(self):
        for payload in ({'regionais': {}}, fixtures.payload([]), fixtures.payload([
                fixtures.record(coleta_status_confirmada=False)])):
            self.assertEqual(self.prepare(current=payload), {})

    def test_historical_extra_sql_identity_does_not_enter_current_snapshot(self):
        old = list(self.publication.rows[0])
        old[1] = 'HISTORICAL'
        result = self.prepare(rows=[*self.rows, (*old, False)])
        self.assertEqual(set(result), {('REG_A', 'LINK_PRIVATE')})

    def test_invalid_or_missing_authority_never_falls_back(self):
        for authority in ((), (2, 9, self.current), (1, 0, self.current)):
            conn, _ = self.connection(authority)
            with self.subTest(version=authority[:2]), self.assertRaises(reader.LinkReadError):
                self.fetch(conn)
        conn, cursor = self.connection()
        cursor.fetchone.return_value = None
        with self.assertRaises(reader.LinkReadError):
            self.fetch(conn)

    def test_backend_change_or_sql_error_invalidates_read_without_retry(self):
        conn, cursor = self.connection()
        with patch.object(storage, 'enabled', side_effect=[True, False]), self.assertRaises(reader.LinkReadError):
            self.fetch(conn)
        cursor.execute.side_effect = RuntimeError('PRIVATE_SECRET')
        with self.assertRaises(reader.LinkReadError) as error:
            self.fetch(conn)
        self.assertNotIn('PRIVATE_SECRET', str(error.exception))

    def test_custom_source_or_invalid_configuration_is_blocked_before_connection(self):
        for context in (patch.object(reader, 'CATALOG_PATH', Path('custom.json')),
                        patch.object(storage, 'enabled', side_effect=RuntimeError('PRIVATE'))):
            with context, patch.object(operational_postgres, 'connect_collector') as connect:
                with self.assertRaises(reader.LinkReadError):
                    reader.fetch_snapshot()
                connect.assert_not_called()


class LinkReaderFixtureIsolationTest(unittest.TestCase):
    def test_legacy_reader_suite_ignores_host_regional_sql_selection(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / 'regional-storage.json'
            guard = Path(folder) / 'regional-sql-only.json'
            config.write_text('{"backend":"postgresql"}')
            guard.write_text('{"version":1}')
            original = config.read_bytes(), guard.read_bytes()
            with patch.object(storage, 'CONFIG_PATH', config), patch.object(storage, 'REQUIRED_PATH', guard), \
                    patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                    patch.object(operational_postgres, 'connect_collector',
                                 side_effect=AssertionError('No production SQL')) as connect:
                self.assertTrue(storage.enabled())
                suite = unittest.defaultTestLoader.loadTestsFromTestCase(reader_fixtures.LinkReaderTest)
                result = unittest.TestResult()
                suite.run(result)
                self.assertTrue(result.wasSuccessful(), 'Legacy fixture inherited regional authority')
                connect.assert_not_called()
                self.assertTrue(storage.enabled())
            self.assertEqual((config.read_bytes(), guard.read_bytes()), original)


if __name__ == '__main__':
    unittest.main()
