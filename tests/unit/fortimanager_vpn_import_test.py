import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import capture_fortimanager_vpns as capture
from scripts.database import import_fortimanager_vpns as importer
from tests.unit.fortimanager_vpn_capture_test import inputs, record, resign


def payload():
    stamp = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
    return capture.capture(*inputs([record(coletado_em=stamp),
                                    record(tunel='SECOND', regional='SEM_REGIONAL',
                                           status='offline', coletado_em=stamp)]))


class Cursor:
    def __init__(self):
        self.data = {table: [] for table in importer.TABLE_COLUMNS}
        self.present = {table: True for table in self.data}
        self.regions = ['REG_A']
        self.locked = True
        self.corrupt = False
        self.statements = []
        self.answer = []

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        if sql.startswith(('SET ', 'LOCK TABLE ')):
            return
        if sql == "SELECT pg_catalog.current_setting('transaction_isolation')":
            self.answer = [('read committed',)]
            return
        if sql == 'SELECT pg_catalog.pg_advisory_xact_lock(1179995906,48)':
            return
        if sql == "SELECT pg_catalog.to_regclass('operacional.vpn_observation_runtime') IS NOT NULL":
            self.answer = [(False,)]
            return
        if sql.startswith('SELECT pg_try_advisory'):
            self.answer = [(self.locked,)]
        elif sql.startswith('SELECT codigo'):
            self.answer = [(code,) for code in self.regions]
        elif sql == 'SELECT to_regclass(%s)':
            table = params[0].split('.')[1]
            exists = table == 'vpns' or self.present[table]
            self.answer = [(params[0] if exists else None,)]
        elif sql.startswith('SELECT count(*)'):
            table = sql.split('operacional.')[1]
            self.answer = [(3 if table == 'vpns' else len(self.data[table]),)]
        elif sql.startswith('INSERT INTO '):
            table = sql.split('operacional.')[1].split(' ')[0]
            self.data[table].append(params)
        elif sql.startswith('SELECT ') and ' FROM operacional.' in sql:
            table = sql.split(' FROM operacional.')[1]
            self.answer = [] if self.corrupt else list(self.data[table])
        else:
            raise AssertionError(sql)

    def fetchone(self):
        return self.answer[0]

    def fetchall(self):
        return self.answer


def connection(cursor):
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cursor
    return conn


class FortiManagerVPNImportTest(unittest.TestCase):
    def setUp(self):
        self.payload = payload()
        self.catalog = importer.build_catalog(capture.encode(self.payload))
        self.cursor = Cursor()
        self.conn = connection(self.cursor)
        identity = patch.object(importer, '_identity')
        identity.start()
        self.addCleanup(identity.stop)

    def test_projection_preserves_unbound_status_and_private_repr(self):
        rows = self.catalog.rows['vpns_fortimanager']
        self.assertEqual(len(rows), 2)
        pending = next(row for row in rows if row[4] == 'SECOND')
        self.assertIsNone(pending[5])
        self.assertEqual(pending[7], 'ausente')
        self.assertEqual(pending[9], 'offline')
        self.assertNotIn('PRIVATE', repr(self.catalog))
        for table, columns in importer.TABLE_COLUMNS.items():
            self.assertTrue(all(len(row) == len(columns) for row in self.catalog.rows[table]))

    def test_check_works_before_migration_and_with_partial_schema(self):
        for presence in ({key: False for key in self.cursor.present},
                         {'fontes_vpns_fortimanager': True, 'vpns_fortimanager': False}):
            self.cursor.present = presence
            result = importer.inspect_catalog(self.conn, self.catalog)
            self.assertTrue(result['destino_compativel'])
            self.assertFalse(result['tabelas_fortimanager_preparadas'])
            self.assertIsNone(result['contagens_fortimanager'])
            self.assertEqual(result['vpns_ssh_existentes'], 3)
        self.assertFalse(any(sql.startswith('INSERT') for sql, _ in self.cursor.statements))

    def test_readonly_empty_then_matching_content(self):
        result = importer.inspect_catalog(self.conn, self.catalog)
        self.assertTrue(result['tabelas_fortimanager_vazias'])
        self.assertFalse(result['conteudo_confere_com_captura'])
        self.cursor.data = {table: list(rows) for table, rows in self.catalog.rows.items()}
        result = importer.inspect_catalog(self.conn, self.catalog)
        self.assertTrue(result['conteudo_confere_com_captura'])
        self.assertIn('READ ONLY', self.cursor.statements[0][0])

    def test_write_is_parameterized_separate_and_verified(self):
        importer.write_catalog(self.conn, self.catalog)
        inserts = [(sql, params) for sql, params in self.cursor.statements if sql.startswith('INSERT')]
        self.assertEqual(len(inserts), 3)
        self.assertTrue(all('PRIVATE' not in sql and params for sql, params in inserts))
        self.assertEqual(self.cursor.data['vpns_fortimanager'], list(self.catalog.rows['vpns_fortimanager']))
        self.assertIn(('LOCK TABLE operacional.regionais IN ACCESS SHARE MODE', None), self.cursor.statements)
        self.assertFalse(any(sql.startswith(('UPDATE ', 'DELETE ', 'ALTER ')) for sql, _ in self.cursor.statements))
        self.conn.commit.assert_not_called()

    def test_repeat_initial_load_is_blocked(self):
        importer.write_catalog(self.conn, self.catalog)
        self.cursor.statements.clear()
        with self.assertRaises(importer.ImportErrorSafe):
            importer.write_catalog(self.conn, self.catalog)
        self.assertFalse(any(sql.startswith('INSERT') for sql, _ in self.cursor.statements))

    def test_missing_schema_busy_lock_or_catalog_divergence_blocks_writes(self):
        for reason in ('schema', 'lock', 'regions'):
            cursor = Cursor()
            if reason == 'schema':
                cursor.present['vpns_fortimanager'] = False
            elif reason == 'lock':
                cursor.locked = False
            else:
                cursor.regions = ['OTHER']
            with self.subTest(reason=reason), self.assertRaises(importer.ImportErrorSafe):
                importer.write_catalog(connection(cursor), self.catalog)
            self.assertFalse(any(sql.startswith('INSERT') for sql, _ in cursor.statements))

    def test_final_mismatch_raises_instead_of_reporting_success(self):
        self.cursor.corrupt = True
        with self.assertRaises(importer.ImportErrorSafe):
            importer.write_catalog(self.conn, self.catalog)

    def test_future_capture_blocks_insertion(self):
        self.payload['capturado_em'] = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        resign(self.payload)
        catalog = importer.build_catalog(capture.encode(self.payload))
        with self.assertRaises(importer.ImportErrorSafe):
            importer.write_catalog(self.conn, catalog)
        self.assertFalse(any(sql.startswith('INSERT') for sql, _ in self.cursor.statements))

    def test_cli_simulation_and_guards_do_not_connect(self):
        with TemporaryDirectory() as folder:
            source = Path(folder) / 'capture.json'
            source.write_bytes(capture.encode(self.payload))
            for extra, host, expected in (([], 'OTHER', 0), (['--check-database'], 'OTHER', 1),
                                           (['--apply', '--expected-digest', 'wrong'], 'RIGEL', 1)):
                with self.subTest(extra=extra), patch.dict('os.environ', {'COMPUTERNAME': host}), \
                        patch('sys.stdout', new_callable=io.StringIO), \
                        patch('sys.stderr', new_callable=io.StringIO):
                    self.assertEqual(importer.main(['--source', str(source)] + extra), expected)

    def test_sql_schema_is_transactional_isolated_and_minimal_privilege(self):
        sql = (importer.ROOT / 'scripts/database/sql/031_fortimanager_vpn_catalog.sql').read_text()
        self.assertIn('BEGIN;', sql)
        self.assertIn('COMMIT;', sql)
        self.assertIn("current_database() <> 'sentinel'", sql)
        self.assertIn('inet_server_port() IS DISTINCT FROM 5433', sql)
        self.assertIn('E:/Sentinel/PostgreSQL/data', sql)
        self.assertNotIn('ALTER TABLE', sql)
        self.assertNotIn('operacional.vpns ', sql)
        self.assertIn('PRIMARY KEY (dispositivo_namespace, dispositivo_nome, vdom, tunel)', sql)
        self.assertIn('GRANT SELECT, INSERT', sql)
        self.assertNotIn('GRANT UPDATE', sql)
        self.assertNotIn('GRANT DELETE', sql)

    def test_cli_check_uses_readonly_and_returns_counts_without_private_values(self):
        with TemporaryDirectory() as folder:
            source = Path(folder) / 'capture.json'
            source.write_bytes(capture.encode(self.payload))
            with patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL'}), \
                    patch('services.operational_postgres.connect_collector') as connect, \
                    patch('sys.stdout', new_callable=io.StringIO) as output:
                connect.return_value.__enter__.return_value = self.conn
                self.assertEqual(importer.main(['--source', str(source), '--check-database']), 0)
                connect.assert_called_once_with(read_only=True)
                result = json.loads(output.getvalue())
                self.assertEqual(result['banco']['vpns_ssh_existentes'], 3)
                self.assertTrue(result['postgresql_acessado'])
                self.assertNotIn('PRIVATE', output.getvalue())

    def test_cli_commit_failure_never_prints_success_or_raw_database_error(self):
        with TemporaryDirectory() as folder:
            source = Path(folder) / 'capture.json'
            source.write_bytes(capture.encode(self.payload))
            with patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL'}), \
                    patch('services.operational_postgres.connect_collector') as connect, \
                    patch('sys.stdout', new_callable=io.StringIO) as output, \
                    patch('sys.stderr', new_callable=io.StringIO) as error:
                connect.return_value.__enter__.return_value = self.conn
                connect.return_value.__exit__.side_effect = RuntimeError('PRIVATE-SECRET')
                args = ['--source', str(source), '--apply', '--expected-digest', self.catalog.digest]
                self.assertEqual(importer.main(args), 1)
                connect.assert_called_once_with(read_only=False)
                self.assertEqual(output.getvalue(), '')
                self.assertNotIn('PRIVATE', error.getvalue())


if __name__ == '__main__':
    unittest.main()
