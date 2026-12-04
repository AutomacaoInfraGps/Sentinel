from copy import deepcopy
from datetime import datetime, timedelta, timezone
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.database import capture_fortimanager_vpns as capture
from scripts.database import sync_fortimanager_vpns as sync
from scripts.database.import_fortimanager_vpns import build_catalog
from tests.unit.fortimanager_vpn_capture_test import resign
from tests.unit.fortimanager_vpn_import_test import Cursor, connection, payload


class SyncCursor(Cursor):
    def __init__(self, catalog):
        super().__init__()
        self.initial = catalog.rows[sync.SOURCE_TABLE][0]
        self.marker = None
        self.rows = [(*row, True) for row in catalog.rows[sync.DATA_TABLE]]

    def execute(self, sql, params=None):
        if sql.startswith('SELECT ') and 'count(*)' not in sql and ' FROM operacional.' in sql:
            table = sql.split(' FROM operacional.')[1].split(' ')[0]
            if table in (sync.SOURCE_TABLE, sync.DATA_TABLE, sync.MARKER_TABLE):
                self.statements.append((sql, params))
                if table == sync.SOURCE_TABLE:
                    self.answer = [self.initial]
                elif table == sync.MARKER_TABLE:
                    self.answer = [self.marker]
                else:
                    self.answer = list(self.rows)
                return
        if sql.startswith('UPDATE operacional.' + sync.DATA_TABLE):
            self.statements.append((sql, params))
            self.rows = [(*row[:-1], False) for row in self.rows]
            return
        if sql.startswith('INSERT INTO operacional.' + sync.DATA_TABLE):
            self.statements.append((sql, params))
            self.rows = [row for row in self.rows if row[:5] != params[:5]] + [(*params, True)]
            return
        if sql.startswith('INSERT INTO operacional.' + sync.MARKER_TABLE):
            self.statements.append((sql, params))
            self.marker = params[1:]
            return
        super().execute(sql, params)


class FortiManagerVPNSyncTest(unittest.TestCase):
    def setUp(self):
        self.payload = payload()
        # Leave enough room for deterministic newer/older observations, without future times.
        self.payload['capturado_em'] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        resign(self.payload)
        self.catalog = build_catalog(capture.encode(self.payload))
        self.cursor = SyncCursor(self.catalog)
        self.conn = connection(self.cursor)
        identity = patch.object(sync, '_identity')
        identity.start()
        self.addCleanup(identity.stop)

    def changed(self, *, seconds=5, mutation=None):
        data = deepcopy(self.payload)
        data['capturado_em'] = (datetime.fromisoformat(data['capturado_em']) + timedelta(seconds=seconds)).isoformat()
        for row in data['vpns']:
            row['coletado_em'] = (datetime.fromisoformat(row['coletado_em']) + timedelta(seconds=seconds)).isoformat()
        if mutation:
            mutation(data)
        resign(data)
        return build_catalog(capture.encode(data))

    def initialize(self):
        self.assertEqual(sync.write_catalog(self.conn, self.catalog), 'sincronizado')
        self.cursor.statements.clear()

    def assert_no_writes(self):
        self.assertFalse(any(sql.startswith(('INSERT ', 'UPDATE ', 'DELETE ')) for sql, _ in self.cursor.statements))

    def test_initial_report_readonly_and_initialization_idempotence(self):
        report = sync.inspect_catalog(self.conn, self.catalog)
        self.assertFalse(any(report[key] for key in sync.BLOCKED))
        self.assertTrue(report['conteudo_atual_confere'])
        self.assert_no_writes()
        self.initialize()
        self.assertEqual(sync.write_catalog(self.conn, self.catalog), 'ja_sincronizado')
        self.assert_no_writes()

    def test_new_capture_requires_initial_baseline_before_first_sync(self):
        with self.assertRaises(sync.ImportErrorSafe):
            sync.write_catalog(self.conn, self.changed())
        self.assert_no_writes()

    def test_corrupt_initial_content_blocks_initialization(self):
        self.cursor.rows.pop()
        with self.assertRaises(sync.ImportErrorSafe):
            sync.write_catalog(self.conn, self.catalog)
        self.assert_no_writes()

    def test_newer_collection_updates_status_without_touching_initial_or_ssh(self):
        self.initialize()
        newer = self.changed(mutation=lambda data: data['vpns'][0].update(status='offline'))
        initial = self.cursor.initial
        self.assertEqual(sync.write_catalog(self.conn, newer), 'sincronizado')
        self.assertEqual(self.cursor.initial, initial)
        self.assertTrue(sync.inspect_catalog(self.conn, newer)['conteudo_ja_sincronizado'])
        writes = [sql for sql, _ in self.cursor.statements if sql.startswith(('UPDATE ', 'INSERT '))]
        self.assertTrue(all(sync.DATA_TABLE in sql or sync.MARKER_TABLE in sql for sql in writes))
        self.assertTrue(all('PRIVATE' not in sql for sql in writes))
        self.conn.commit.assert_not_called()

    def test_disappeared_tunnel_is_preserved_not_forced_offline(self):
        self.initialize()
        newer = self.changed(mutation=lambda data: data['vpns'].pop())
        sync.write_catalog(self.conn, newer)
        self.assertEqual(len(self.cursor.rows), 2)
        retired = next(row for row in self.cursor.rows if not row[-1])
        original = next(row for row in self.catalog.rows[sync.DATA_TABLE] if row[:5] == retired[:5])
        self.assertEqual(retired[:-1], original)

    def test_older_collection_rejected(self):
        self.initialize()
        with self.assertRaises(sync.ImportErrorSafe):
            sync.write_catalog(self.conn, self.changed(seconds=-5))
        self.assert_no_writes()

    def test_same_collection_changed_status_or_membership_rejected(self):
        self.initialize()
        for mutation in (lambda data: data['vpns'][0].update(status='offline'),
                         lambda data: data['vpns'].pop()):
            with self.subTest(mutation=mutation), self.assertRaises(sync.ImportErrorSafe):
                sync.write_catalog(self.conn, self.changed(seconds=0, mutation=mutation))
            self.assert_no_writes()

    def test_new_freeze_of_same_evidence_is_not_conflict(self):
        self.initialize()
        data = deepcopy(self.payload)
        data['capturado_em'] = (datetime.fromisoformat(data['capturado_em']) + timedelta(seconds=5)).isoformat()
        resign(data)
        newer = build_catalog(capture.encode(data))
        self.assertEqual(sync.write_catalog(self.conn, newer), 'sincronizado')

    def test_changed_hub_blocked(self):
        self.initialize()
        def change(data):
            for row in data['vpns']:
                row['device'] = 'OTHER'
        with self.assertRaises(sync.ImportErrorSafe):
            sync.write_catalog(self.conn, self.changed(mutation=change))
        self.assert_no_writes()

    def test_busy_lock_blocks(self):
        self.cursor.locked = False
        with self.assertRaises(sync.ImportErrorSafe):
            sync.write_catalog(self.conn, self.catalog)
        self.assert_no_writes()

    def test_final_readback_failure_raises(self):
        original = sync._report
        with patch.object(sync, '_report', wraps=sync._report) as report:
            calls = []
            def verify(*args):
                result = original(*args)
                calls.append(result)
                if len(calls) == 2:
                    result['conteudo_ja_sincronizado'] = False
                return result
            report.side_effect = verify
            with self.assertRaises(sync.ImportErrorSafe):
                sync.write_catalog(self.conn, self.catalog)

    def test_cli_guards_and_commit_failure_are_safe(self):
        with TemporaryDirectory() as folder:
            source = Path(folder) / 'capture.json'
            source.write_bytes(capture.encode(self.payload))
            with patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL'}), \
                    patch('services.operational_postgres.connect_collector') as connect, \
                    patch('sys.stdout', new_callable=io.StringIO) as output, \
                    patch('sys.stderr', new_callable=io.StringIO) as error:
                self.assertEqual(sync.main(['--current', '--apply']), 1)
                self.assertEqual(sync.main(['--source', str(source), '--apply', '--expected-digest', 'wrong']), 1)
                connect.assert_not_called()
                connect.return_value.__enter__.return_value = self.conn
                connect.return_value.__exit__.side_effect = RuntimeError('PRIVATE-SECRET')
                self.assertEqual(sync.main(['--source', str(source), '--apply', '--expected-digest', self.catalog.digest]), 1)
                self.assertEqual(output.getvalue(), '')
                self.assertNotIn('PRIVATE', error.getvalue())

    def test_migration_preserves_initial_source_and_does_not_grant_delete(self):
        sql = (sync.ROOT / 'scripts/database/sql/032_fortimanager_vpn_sync.sql').read_text()
        self.assertIn("inet_server_port() IS DISTINCT FROM 5433", sql)
        self.assertIn('E:/Sentinel/PostgreSQL/data', sql)
        self.assertIn('ADD COLUMN presente_na_captura boolean NOT NULL DEFAULT true', sql)
        self.assertNotIn('ALTER TABLE operacional.fontes_', sql)
        self.assertNotIn('ALTER TABLE operacional.vpns\n', sql)
        self.assertNotIn('GRANT DELETE', sql)


if __name__ == '__main__':
    unittest.main()
