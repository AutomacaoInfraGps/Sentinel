"""Authority reconciliation uses one read-only SQL snapshot, not a live database."""

from contextlib import ExitStack
from copy import deepcopy
from datetime import timedelta
import io
import json
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_server_postgres as audit
from services import operational_postgres, regional_structure_storage as storage
from services import server_catalog_reader as reader
from services.regional_structure_repository import READ_SQL
from services.operational_server_postgres import prepare_server_snapshot
from tests.unit import operational_server_postgres_audit_test as fixtures


class ServerCatalogPrimarySourceTest(unittest.TestCase):
    def setUp(self):
        fixtures.OperationalServerPostgresAuditTest.setUp(self)
        self.source['regionais']['REG_A']['servidores'][0]['senha'] = {'credential_ref': 'synthetic/ref'}
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for context in (
            patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}),
            patch.object(storage, 'enabled', return_value=True),
            patch.object(Path, 'read_bytes', side_effect=AssertionError('No JSON access')),
            patch.object(audit, '_identity'),
            patch('core.secret_store.JsonSecretStore', side_effect=AssertionError('No vault')),
            patch.object(reader, '_now', return_value=self.snapshot.published_at + timedelta(minutes=1)),
        ):
            self.stack.enter_context(context)

    def connection(self, *, authority=None, regions=None, rows=None, marker=None):
        conn = MagicMock()
        conn.__enter__.return_value = conn
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [authority if authority is not None else (1, 7, self.source),
                                       self.marker if marker is None else marker]
        cursor.fetchall.side_effect = [self.regions if regions is None else regions,
                                       self.rows if rows is None else rows]
        return conn, cursor

    def fetch(self, conn):
        with patch.object(operational_postgres, 'connect_collector', return_value=conn) as connect:
            value = reader.fetch_snapshot()
        connect.assert_called_once_with(read_only=True)
        return value

    def test_authority_projection_and_marker_share_one_readonly_cursor(self):
        conn, cursor = self.connection()
        value = self.fetch(conn)
        self.assertEqual(set(value), {('REG_A', 'srv1')})
        self.assertEqual(set(value[('REG_A', 'srv1')]), set(reader.FIELDS))
        conn.cursor.assert_called_once_with()
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(statements[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        self.assertEqual(sum(sql.startswith('SET TRANSACTION') for sql in statements), 1)
        self.assertLess(statements.index(READ_SQL), next(i for i, sql in enumerate(statements)
                                                       if 'FROM operacional.servidores' in sql))
        self.assertTrue(all(sql.startswith(('SET ', 'SELECT ')) for sql in statements))
        conn.commit.assert_not_called()
        self.assertNotIn('synthetic/ref', repr(value))
        self.assertNotIn('PRIVATE_PASSWORD', repr(value))

    def test_newer_observations_are_not_copied_into_inventory(self):
        row = list(self.rows[0])
        row[8], row[10], row[11] = 'offline', row[10] + timedelta(minutes=1), 123
        conn, _ = self.connection(rows=[tuple(row)])
        value = self.fetch(conn)[('REG_A', 'srv1')]
        for field in ('status', 'ultima_verificacao', 'tempo_resposta', 'senha', 'usuario'):
            self.assertNotIn(field, value)

    def test_missing_invalid_or_secret_bearing_authority_is_not_empty_success(self):
        private = deepcopy(self.source)
        private['regionais']['REG_A']['servidores'][0]['senha'] = 'PRIVATE'
        for authority in ((), (1, 0, self.source), (2, 7, self.source), (1, 7, private)):
            conn, _ = self.connection(authority=authority)
            with self.subTest(authority_version=authority[:2]), self.assertRaises(reader.CatalogReadError) as error:
                self.fetch(conn)
            self.assertNotIn('PRIVATE', str(error.exception))
        conn, cursor = self.connection()
        cursor.fetchone.side_effect = [None]
        with self.assertRaises(reader.CatalogReadError):
            self.fetch(conn)

    def test_matching_marker_does_not_hide_changed_projection(self):
        row = list(self.rows[0])
        row[2] = 'DIFFERENT'
        for rows in ([], [tuple(row)], [*self.rows, *self.rows]):
            conn, _ = self.connection(rows=rows)
            with self.subTest(count=len(rows)), self.assertRaises(ValueError):
                self.fetch(conn)

    def test_explicit_empty_primary_is_supported(self):
        source = {'regionais': {}, 'configuracao': self.source['configuracao']}
        snapshot = prepare_server_snapshot(source, allow_empty_regionals=True)
        conn, _ = self.connection(authority=(1, 1, source), regions=[], rows=[],
                                  marker=(snapshot.published_at, snapshot.digest))
        self.assertEqual(self.fetch(conn), {})

    def test_source_or_configuration_failure_never_reads_legacy_or_uses_another_connection(self):
        with patch.object(storage, 'enabled', side_effect=RuntimeError('PRIVATE')), \
                patch.object(operational_postgres, 'connect_collector') as connect:
            with self.assertRaises(reader.CatalogReadError):
                reader.fetch_snapshot()
            connect.assert_not_called()
        conn, cursor = self.connection()
        cursor.execute.side_effect = RuntimeError('PRIVATE')
        with self.assertRaises(reader.CatalogReadError) as error:
            self.fetch(conn)
        self.assertNotIn('PRIVATE', str(error.exception))

    def test_mode_change_during_read_invalidates_result(self):
        conn, _ = self.connection()
        with patch.object(storage, 'enabled', side_effect=[True, False]), \
                self.assertRaises(reader.CatalogReadError):
            self.fetch(conn)

    def test_cli_reports_sql_origin_revision_and_atomicity_without_identifiers(self):
        conn, _ = self.connection()
        with patch.object(audit, 'connect_collector', return_value=conn) as connect, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
        connect.assert_called_once_with(read_only=True)
        report = json.loads(output.getvalue())
        self.assertTrue(report['cadastro_publicado_confere_com_sql'])
        self.assertTrue(report['cadastro_e_banco_capturados_atomicamente'])
        self.assertEqual(report['origem_cadastro'], 'postgresql')
        self.assertEqual(report['revisao_cadastro_regional'], 7)
        self.assertFalse(report['cadastro_json_lido'])
        for sensitive in ('PRIVATE', 'srv1', '192.0.2.1', 'synthetic/ref'):
            self.assertNotIn(sensitive, output.getvalue())

    def test_cli_refuses_custom_file_in_sql_mode_before_connection(self):
        with patch.object(audit, 'connect_collector') as connect, \
                patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(audit.main(['--source', 'not-the-canonical-source.json']), 1)
        connect.assert_not_called()


if __name__ == '__main__':
    unittest.main()
