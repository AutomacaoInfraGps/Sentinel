"""Restricted notification-state bootstrap never merges users, infers time or changes runtime."""

import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import import_notification_state_catalog as catalog


def payload():
    return {'users': {'PRIVATE_USER': {'seen_ids': ['a' * 24, 'external:PRIVATE'],
                                      'dismissed_ids': ['a' * 24],
                                      'viewed_at': '2026-12-10T14:00:00'},
                      'private_user': {'seen_ids': ['a' * 24], 'cleared_at': None}}}


def build(value=None):
    return catalog.build_notification_state_catalog(json.dumps(payload() if value is None else value).encode())


class NotificationStateCatalogTest(unittest.TestCase):
    def test_exact_user_id_type_and_order_preserved_without_fusion(self):
        result = build()
        self.assertEqual(len(result.users), 2)
        self.assertEqual(len(result.marks), 4)
        self.assertEqual(result.users[0], ('PRIVATE_USER', True, True, True, '2026-12-10T14:00:00', False, None))
        self.assertEqual(result.users[1], ('private_user', True, False, False, None, True, None))
        self.assertEqual(result.marks[:3], (('PRIVATE_USER', 'vista', 1, 'a' * 24),
                                         ('PRIVATE_USER', 'vista', 2, 'external:PRIVATE'),
                                         ('PRIVATE_USER', 'dispensada', 1, 'a' * 24)))

    def test_summary_and_repr_never_export_user_ids_or_dates(self):
        result = build()
        summary = result.summary()
        self.assertEqual(summary['marcas_vistas'], 3)
        self.assertEqual(summary['marcas_dispensadas'], 1)
        self.assertEqual(summary['datas_sem_fuso_preservadas_como_texto'], 1)
        self.assertNotIn('PRIVATE', json.dumps(summary))
        self.assertNotIn('2026-12-10', json.dumps(summary))
        self.assertNotIn('PRIVATE', repr(result))

    def test_empty_lists_and_missing_fields_are_not_the_same_registration(self):
        absent = build({'users': {'PRIVATE': {}}})
        empty = build({'users': {'PRIVATE': {'seen_ids': [], 'dismissed_ids': []}}})
        self.assertNotEqual(absent.users, empty.users)
        self.assertNotEqual(absent.digest, empty.digest)
        self.assertEqual(absent.marks, ())

    def test_duplicate_ids_null_lists_overflow_and_invalid_items_blocked(self):
        for values in (None, 'bad', [False], [''], ['a', 'a'], ['a\x00b'], ['a'] * 2001):
            with self.assertRaises(catalog.ImportErrorSafe):
                build({'users': {'PRIVATE': {'seen_ids': values}}})

    def test_nonhex_and_whitespace_in_notification_ids_preserved_exactly(self):
        result = build({'users': {'PRIVATE': {'seen_ids': [' external:ID ', 'EXTERNAL:ID']}}})
        self.assertEqual([row[3] for row in result.marks], [' external:ID ', 'EXTERNAL:ID'])

    def test_empty_source_unknown_fields_invalid_users_and_duplicate_json_blocked(self):
        for value in ({}, {'users': {}}, {'users': []}, {'users': {'': {}}},
                      {'users': {' PRIVATE ': {}}}, {'users': {'PRIVATE': []}},
                      {'users': {'PRIVATE': {'password': 'SECRET_PRIVATE'}}}, {'users': {'PRIVATE': {}}, 'extra': 1}):
            with self.assertRaises(catalog.ImportErrorSafe):
                build(value)
        with self.assertRaises(catalog.ImportErrorSafe):
            catalog.build_notification_state_catalog(b'{"users":{"PRIVATE":{},"PRIVATE":{}}}')

    def test_dates_remain_text_with_explicit_offset_or_no_timezone(self):
        for stamp in ('2026-12-10T12:00:00', '2026-12-10T12:00:00-03:00', '2026-12-10T15:00:00Z', None):
            result = build({'users': {'PRIVATE': {'viewed_at': stamp}}})
            self.assertEqual(result.users[0][4], stamp)
        for stamp in ('bad', '', False, '2026-12-10', '2026-12-10T12:00:00\x00'):
            with self.assertRaises(catalog.ImportErrorSafe):
                build({'users': {'PRIVATE': {'viewed_at': stamp}}})

    def test_hash_and_digest_pin_exact_source_bytes(self):
        data = json.dumps(payload()).encode()
        first = catalog.build_notification_state_catalog(data)
        second = catalog.build_notification_state_catalog(data + b' ')
        self.assertEqual(first.users, second.users)
        self.assertNotEqual(first.source_sha256, second.source_sha256)
        self.assertNotEqual(first.digest, second.digest)

    def cursor(self, fetchone, fetchall=()):
        connection, cursor = MagicMock(), MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchone.side_effect = fetchone
        cursor.fetchall.side_effect = fetchall
        return connection, cursor

    def test_inspection_is_bulk_read_only(self):
        connection, cursor = self.cursor([('sentinel', 'sentinel_collector', 5433), (0,), (0,), (0,)])
        self.assertTrue(catalog.inspect_notification_state_catalog(connection)['tabelas_estado_notificacoes_vazias'])
        queries = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertIn('READ ONLY', queries[0])
        self.assertTrue(all(sql.startswith(('SELECT ', 'SET ')) for sql in queries))
        connection.commit.assert_not_called()

    def test_writer_uses_parameters_lock_and_full_readback_without_updates(self):
        result = build()
        source = (catalog.SOURCE_ID, result.source_sha256, result.digest)
        connection, cursor = self.cursor([('sentinel', 'sentinel_collector', 5433), (True,), (0,), (0,), (0,)],
                                         [[source], list(reversed(result.users)), list(reversed(result.marks))])
        catalog.write_notification_state_catalog(connection, result)
        queries = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertTrue(any('pg_try_advisory_xact_lock' in sql for sql in queries))
        self.assertEqual(sum(' IN ROW EXCLUSIVE MODE' in sql for sql in queries), 3)
        self.assertFalse(any(sql.startswith(('DELETE ', 'UPDATE ', 'TRUNCATE ')) for sql in queries))
        self.assertNotIn('PRIVATE', '\n'.join(queries))
        self.assertEqual(sum(sql.startswith('INSERT ') for sql in queries), 1 + len(result.users) + len(result.marks))
        connection.commit.assert_not_called()

    def test_bootstrap_lock_plan_works_with_select_insert_only_permissions(self):
        result = build()
        source = (catalog.SOURCE_ID, result.source_sha256, result.digest)
        connection, cursor = self.cursor([('sentinel', 'sentinel_collector', 5433), (True,), (0,), (0,), (0,)],
                                         [[source], list(result.users), list(result.marks)])

        def enforce_privileges(sql, parameters=None):
            if sql.startswith('LOCK TABLE ') and not sql.endswith(' IN ROW EXCLUSIVE MODE'):
                raise PermissionError('InsufficientPrivilege')
            if sql.startswith(('UPDATE ', 'DELETE ', 'TRUNCATE ', 'GRANT ', 'SET ROLE ')):
                raise PermissionError('InsufficientPrivilege')

        cursor.execute.side_effect = enforce_privileges
        catalog.write_notification_state_catalog(connection, result)
        lock = next(call for call in cursor.execute.call_args_list if 'pg_try_advisory_xact_lock' in call.args[0])
        self.assertEqual(lock.args[1], catalog.BOOTSTRAP_LOCK)

    def test_refuses_busy_lock_nonempty_destination_and_wrong_instance(self):
        for first in ([('sentinel', 'sentinel_collector', 5433), (False,)],
                      [('sentinel', 'sentinel_collector', 5433), (True,), (1,), (0,), (0,)],
                      [('OTHER_PRIVATE', 'sentinel_collector', 5433)]):
            connection, cursor = self.cursor(first)
            with self.assertRaises(catalog.ImportErrorSafe):
                catalog.write_notification_state_catalog(connection, build())
            self.assertFalse(any(call.args[0].startswith('INSERT ') for call in cursor.execute.call_args_list))

    def test_wrong_readback_source_user_flags_or_mark_content_aborts(self):
        result = build()
        source = (catalog.SOURCE_ID, result.source_sha256, result.digest)
        altered = list(result.marks)
        altered[0] = (*altered[0][:3], 'OTHER_PRIVATE')
        for rows in ([[('wrong',)], [], []], [[source], [], list(result.marks)],
                     [[source], list(result.users), altered]):
            connection, _ = self.cursor([('sentinel', 'sentinel_collector', 5433), (True,), (0,), (0,), (0,)], rows)
            with self.assertRaises(catalog.ImportErrorSafe):
                catalog.write_notification_state_catalog(connection, result)

    def test_simulation_default_has_no_sql_and_does_not_write_source(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'source.json'
            raw = json.dumps(payload()).encode()
            path.write_bytes(raw)
            with patch('services.operational_postgres.connect_collector') as connect, \
                    patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(catalog.main(['--source', str(path)]), 0)
                connect.assert_not_called()
                self.assertEqual(json.loads(output.getvalue())['modo'], 'simulacao_sem_conexao_ao_banco')
                self.assertNotIn('PRIVATE', output.getvalue())
            self.assertEqual(path.read_bytes(), raw)

    def test_sql_guard_and_frozen_source_required_before_file_access(self):
        for host, mode, args in (('DEV', 'production', ['--check-database']),
                                 ('RIGEL', 'hml', ['--apply']), ('RIGEL', 'production', ['--check-database'])):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(Path, 'read_bytes') as read, patch('sys.stderr', new_callable=io.StringIO):
                self.assertEqual(catalog.main(args), 1)
                read.assert_not_called()

    def test_changed_source_or_wrong_digest_blocks_sql_and_errors_are_safe(self):
        raw = json.dumps(payload()).encode()
        with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                patch('services.operational_postgres.connect_collector') as connect:
            for reads in ([raw, raw + b' '], [raw, raw]):
                with patch.object(Path, 'read_bytes', side_effect=reads), patch('sys.stderr', new_callable=io.StringIO) as output:
                    self.assertEqual(catalog.main(['--source', 'PRIVATE_SOURCE', '--apply', '--expected-digest', 'wrong']), 1)
                    self.assertNotIn('PRIVATE', output.getvalue())
            connect.assert_not_called()
        with patch.object(Path, 'read_bytes', side_effect=OSError('SECRET_PRIVATE')), \
                patch('sys.stderr', new_callable=io.StringIO) as output:
            self.assertEqual(catalog.main([]), 1)
            self.assertNotIn('PRIVATE', output.getvalue())

    def test_explicit_check_uses_only_read_only_inspection(self):
        raw = json.dumps(payload()).encode()
        with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                patch.object(Path, 'read_bytes', return_value=raw), \
                patch('services.operational_postgres.connect_collector') as connect, \
                patch.object(catalog, 'inspect_notification_state_catalog', return_value={'contagens': {}}) as inspect, \
                patch.object(catalog, 'write_notification_state_catalog') as write, \
                patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(catalog.main(['--source', 'PRIVATE_SOURCE', '--check-database']), 0)
            connect.assert_called_once_with(read_only=True)
            inspect.assert_called_once()
            write.assert_not_called()

    def test_apply_requires_exact_digest_and_uses_connection_transaction(self):
        raw = json.dumps(payload()).encode()
        digest = catalog.build_notification_state_catalog(raw).digest
        with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                patch.object(Path, 'read_bytes', return_value=raw), \
                patch('services.operational_postgres.connect_collector') as connect, \
                patch.object(catalog, 'write_notification_state_catalog') as write, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(catalog.main(['--source', 'PRIVATE_SOURCE', '--apply', '--expected-digest', digest]), 0)
            connect.assert_called_once_with(read_only=False)
            write.assert_called_once()
            connect.return_value.__exit__.assert_called_once_with(None, None, None)
            self.assertNotIn('PRIVATE', output.getvalue())

    def test_ddl_restricts_privileges_keeps_textual_clock_and_case_sensitive_identity(self):
        sql = (catalog.ROOT / 'scripts/database/sql/033_notification_user_state.sql').read_text()
        self.assertIn("E:/Sentinel/PostgreSQL/data", sql)
        self.assertIn('CREATE ROLE sentinel_notificacoes_reader NOLOGIN', sql)
        self.assertIn('FROM PUBLIC, sentinel_reader, sentinel_api', sql)
        self.assertIn('visualizado_em_textual text', sql)
        self.assertIn('usuario_origem text COLLATE "C"', sql)
        self.assertIn('notificacao_id text COLLATE "C"', sql)
        self.assertNotIn('GRANT UPDATE', sql)
        self.assertNotIn('GRANT DELETE', sql)
        self.assertNotIn('IF NOT EXISTS', sql)


if __name__ == '__main__':
    unittest.main()
