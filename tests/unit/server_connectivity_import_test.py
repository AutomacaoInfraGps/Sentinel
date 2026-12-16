"""Initial-load contracts using synthetic captures and an in-memory SQL double."""
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import capture_server_connectivity as capture
from scripts.database import import_server_connectivity as importer
from scripts.database.import_firewall_cache import ImportErrorSafe


NOW = datetime(2026, 12, 3, 12, 42, tzinfo=timezone.utc)


def frozen(now=NOW, confirmed=True):
    stamp = (now - timedelta(seconds=10)).isoformat()
    payload = dict(version=1, fonte=capture.SOURCE, capturado_em=now.isoformat(),
                   sha256_cadastro='a' * 64, sha256_observacoes_origem='b' * 64, snapshot_atomico=False,
                   observacoes=[dict(codigo_regional='REG_TEST', id_origem='id-1', ip='192.0.2.1',
                       tentativa_em=stamp, confirmada=confirmed, status_ultimo_confirmado='offline',
                       ultima_confirmacao_em=stamp if confirmed else (now - timedelta(days=2)).isoformat(),
                       duracao_ultima_verificacao_segundos=8.82,
                       erro_coleta_codigo=None if confirmed else 'erro_execucao_ping')])
    payload['sha256_projecao'] = capture._hash(payload['observacoes'])
    payload['digest_carga'] = capture._hash(payload)
    return payload


def catalog(**kwargs):
    return importer.build_catalog(capture._encode(frozen(**kwargs)))


class Cursor:
    def __init__(self):
        self.statements = []
        self.data = {table: [] for table in importer.TABLE_COLUMNS}
        self.servers = [('REG_TEST', 'id-1', '192.0.2.1', True, True)]
        self.locked = True
        self.corrupt_readback = False
        self.fail_insert = False
        self.answer = []

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        if sql.startswith(('SET ', 'LOCK TABLE ')):
            self.answer = []
        elif sql.startswith('SELECT current_database()'):
            self.answer = [('sentinel', 'sentinel_collector', 5433)]
        elif sql.startswith('SELECT pg_catalog.current_setting'):
            self.answer = [('read committed',)]
        elif sql.startswith('SELECT pg_catalog.pg_advisory_xact_lock'):
            self.answer = [(None,)]
        elif sql.startswith('SELECT pg_catalog.pg_try_advisory_xact_lock'):
            self.answer = [(self.locked,)]
        elif sql.startswith('SELECT pg_catalog.to_regclass'):
            self.answer = [(False,)]
        elif sql.startswith('SELECT pg_try_advisory_xact_lock'):
            self.answer = [(self.locked,)]
        elif sql.startswith('SELECT codigo FROM operacional.regionais'):
            self.answer = [('REG_TEST',)]
        elif sql.startswith('SELECT codigo_regional,id_origem,host(ip),ativo,presente_no_snapshot'):
            self.answer = self.servers
        elif sql.startswith('SELECT count(*) FROM operacional.'):
            self.answer = [(len(self.data[sql.rsplit('.', 1)[-1]]),)]
        elif sql.startswith('INSERT INTO operacional.'):
            if self.fail_insert:
                raise RuntimeError('PRIVATE-SQL-ERROR')
            table = sql.split()[2].split('.')[1]
            self.data[table].append(params)
        elif sql.startswith('SELECT ') and ' FROM operacional.' in sql:
            table = sql.rsplit('.', 1)[-1]
            self.answer = [] if self.corrupt_readback else self.data[table]
        else:
            raise AssertionError('Unexpected statement: ' + sql)

    def fetchone(self):
        return self.answer[0]

    def fetchall(self):
        return self.answer


def connection(cursor=None):
    cursor = cursor or Cursor()
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value = cursor
    return conn, cursor


class ConnectivityImportTests(unittest.TestCase):
    def test_projection_matches_sql_columns_and_preserves_inconclusive(self):
        value = catalog(confirmed=False)
        for table, columns in importer.TABLE_COLUMNS.items():
            self.assertTrue(all(len(row) == len(columns) for row in value.rows[table]))
        row = dict(zip(importer.OBSERVATION_COLUMNS, value.rows['conectividade_servidores'][0]))
        self.assertFalse(row['confirmada'])
        self.assertEqual(row['status_ultimo_confirmado'], 'offline')
        self.assertLess(row['ultima_confirmacao_em'], row['tentativa_em'])
        self.assertNotIn('192.0.2.1', repr(value))

    def test_inspect_empty_and_full_readonly_without_inserts(self):
        value = catalog()
        for loaded in (False, True):
            conn, cursor = connection()
            if loaded:
                cursor.data = {table: list(rows) for table, rows in value.rows.items()}
            result = importer.inspect_catalog(conn, value)
            self.assertEqual(result['tabelas_conectividade_vazias'], not loaded)
            self.assertEqual(result['conteudo_confere_com_captura'], loaded)
            self.assertTrue(result['tabelas_conectividade_conferidas'])
            self.assertIn('READ ONLY', cursor.statements[0][0])
            self.assertTrue(all(sql.startswith(('SET ', 'SELECT ')) for sql, _ in cursor.statements))

    def test_writer_uses_locks_parameters_readback_and_never_changes_catalog(self):
        value = catalog()
        conn, cursor = connection()
        importer.write_catalog(conn, value)
        inserts = [(sql, params) for sql, params in cursor.statements if sql.startswith('INSERT ')]
        self.assertEqual(len(inserts), 2)
        self.assertTrue(any('pg_try_advisory_xact_lock' in sql for sql, _ in cursor.statements))
        self.assertIn(('LOCK TABLE operacional.servidores IN SHARE MODE', None), cursor.statements)
        for sql, params in inserts:
            self.assertNotIn('192.0.2.1', sql)
            self.assertIsInstance(params, tuple)
        self.assertFalse(any(sql.startswith(('UPDATE ', 'DELETE ', 'ALTER ')) for sql, _ in cursor.statements))
        self.assertTrue(importer._matches(cursor, value))
        conn.commit.assert_not_called()

    def test_repeat_incompatible_and_lock_busy_block_before_insert(self):
        value = catalog()
        for case in ('loaded', 'moved', 'locked'):
            conn, cursor = connection()
            if case == 'loaded':
                cursor.data['fontes_conectividade_servidores'] = list(value.rows['fontes_conectividade_servidores'])
            elif case == 'moved':
                cursor.servers = [('REG_TEST', 'id-1', '192.0.2.99', True, True)]
            else:
                cursor.locked = False
            with self.subTest(case=case), self.assertRaises(ImportErrorSafe):
                importer.write_catalog(conn, value)
            self.assertFalse(any(sql.startswith('INSERT ') for sql, _ in cursor.statements))

    def test_future_capture_blocks_before_insert(self):
        value = catalog(now=datetime.now(timezone.utc) + timedelta(days=2))
        conn, cursor = connection()
        with self.assertRaises(ImportErrorSafe):
            importer.write_catalog(conn, value)
        self.assertFalse(any(sql.startswith('INSERT ') for sql, _ in cursor.statements))

    def test_final_mismatch_raises_so_caller_rolls_back(self):
        conn, cursor = connection()
        cursor.corrupt_readback = True
        with self.assertRaises(ImportErrorSafe):
            importer.write_catalog(conn, catalog())
        conn.commit.assert_not_called()

    def test_cli_offline_simulation_never_connects_or_exports_values(self):
        raw = capture._encode(frozen())
        with patch.object(Path, 'read_bytes', return_value=raw), \
             patch('services.operational_postgres.connect_collector') as connect, redirect_stdout(StringIO()) as output:
            self.assertEqual(importer.main(['--source', 'unused']), 0)
            connect.assert_not_called()
        self.assertFalse(json.loads(output.getvalue())['postgresql_acessado'])
        for value in ('192.0.2.1', 'REG_TEST', 'id-1'):
            self.assertNotIn(value, output.getvalue())

    def test_cli_checks_digest_machine_and_file_before_connection(self):
        raw = capture._encode(frozen())
        for computer, digest in [('OTHER', frozen()['digest_carga']), ('RIGEL', 'bad')]:
            with patch.object(Path, 'read_bytes', return_value=raw), patch.dict(os.environ, {'COMPUTERNAME': computer}), \
                 patch('services.operational_postgres.connect_collector') as connect, redirect_stderr(StringIO()):
                self.assertEqual(importer.main(['--source', 'unused', '--apply', '--expected-digest', digest]), 1)
                connect.assert_not_called()
        with patch.object(Path, 'read_bytes', side_effect=[raw, b'changed']), \
             patch('services.operational_postgres.connect_collector') as connect, redirect_stderr(StringIO()):
            self.assertEqual(importer.main(['--source', 'unused', '--check-database']), 1)
            connect.assert_not_called()

    def test_cli_readonly_check_does_not_call_writer(self):
        with patch.object(Path, 'read_bytes', return_value=capture._encode(frozen())), \
             patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL'}), \
             patch('services.operational_postgres.connect_collector') as connect, \
             patch.object(importer, 'inspect_catalog', return_value={'tabelas_conectividade_vazias': True}), \
             patch.object(importer, 'write_catalog') as writer, redirect_stdout(StringIO()) as output:
            self.assertEqual(importer.main(['--source', 'unused', '--check-database']), 0)
            connect.assert_called_once_with(read_only=True)
            writer.assert_not_called()
        self.assertTrue(json.loads(output.getvalue())['postgresql_acessado'])

    def test_cli_success_only_after_transaction_exit_errors_are_redacted(self):
        for failure in ('none', 'insert', 'commit'):
            conn, cursor = connection()
            cursor.fail_insert = failure == 'insert'
            if failure == 'commit':
                conn.__exit__.side_effect = RuntimeError('PRIVATE-COMMIT-ERROR')
            with patch.object(Path, 'read_bytes', return_value=capture._encode(frozen())), \
                 patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL'}), \
                 patch('services.operational_postgres.connect_collector') as connect, \
                 redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as error:
                connect.return_value = conn
                conn.__enter__.return_value = conn
                self.assertEqual(importer.main(['--source', 'unused', '--apply', '--expected-digest', frozen()['digest_carga']]), int(failure != 'none'))
            self.assertNotIn('PRIVATE', output.getvalue() + error.getvalue())
            if failure != 'none':
                self.assertEqual(output.getvalue(), '')
            else:
                self.assertEqual(json.loads(output.getvalue())['modo'], 'carga_inicial_conectividade_servidores_confirmada')
                self.assertFalse(json.loads(output.getvalue())['sincronizacao_automatica_conectividade'])


if __name__ == '__main__':
    unittest.main()
