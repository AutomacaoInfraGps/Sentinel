from contextlib import contextmanager, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import rehearse_access_review_history as rehearsal
from scripts.database import simulate_access_review_history as simulation
from services import access_review_history_repository as repository
from tests.unit.access_review_history_repository_test import Model, sample


class AccessReviewHistoryRehearsalTest(unittest.TestCase):
    def prepared(self):
        return simulation.PreparedHistory(sample(), 'private-fingerprint')

    def test_native_target_cannot_be_production_restorecheck_or_supplied_arbitrary_name(self):
        for name in ('sentinel', 'postgres', 'sentinel_restorecheck_20261217_185606010571',
                     'sentinel_access_review_rehearsal_20261218_120000_001;DROP DATABASE sentinel', None):
            with self.subTest(name=name), self.assertRaises(repository.AccessReviewHistoryError):
                rehearsal.connect_admin(MagicMock(), name, 'PRIVATE')
        connect = MagicMock()
        name = 'sentinel_access_review_rehearsal_20261218_120000_001'
        rehearsal.connect_admin(connect, name, 'PRIVATE', read_only=True)
        self.assertEqual(connect.call_args.kwargs['dbname'], name)
        self.assertIn('default_transaction_read_only=on', connect.call_args.kwargs['options'])

    def test_exercise_compares_raw_rows_then_checks_fresh_connection_after_rollback(self):
        model = Model()

        @contextmanager
        def factory(*, read_only=False):
            before = deepcopy((model.marker, model.tables))
            try:
                with model.connect(read_only=read_only) as connection:
                    yield connection
            finally:
                model.marker, model.tables = before

        checks = []
        rehearsal.exercise(self.prepared(), factory, lambda cursor: None,
                           lambda: checks.append(True) or True)
        self.assertEqual(checks, [True, True])
        self.assertIsNone(model.marker)
        self.assertTrue(all(not rows for rows in model.tables.values()))

    def test_exercise_refuses_connection_factory_that_actually_commits(self):
        model = Model()
        with self.assertRaises(repository.AccessReviewHistoryError):
            rehearsal.exercise(self.prepared(), model.connect, lambda cursor: None, lambda: True)

    def test_factory_rolls_back_and_closes_on_success_failure_and_rollback_failure(self):
        for fail_body, fail_rollback in ((False, False), (True, False), (False, True)):
            connection = MagicMock(autocommit=False)
            if fail_rollback:
                connection.rollback.side_effect = RuntimeError('PRIVATE rollback')
            with patch.object(rehearsal, 'connect_admin', return_value=connection):
                factory = rehearsal.rollback_factory(None, 'unused', 'PRIVATE')
                try:
                    with factory() as found:
                        self.assertIs(found, connection)
                        if fail_body:
                            raise RuntimeError('PRIVATE body')
                except RuntimeError:
                    self.assertTrue(fail_body or fail_rollback)
            connection.rollback.assert_called_once()
            connection.close.assert_called_once()
            connection.commit.assert_not_called()

    def test_create_database_starts_closed_revokes_public_then_opens_only_generated_name(self):
        class SQL(str):
            def format(self, value):
                return self.replace('{}', '"' + value + '"')

        module = types.SimpleNamespace(sql=types.SimpleNamespace(SQL=SQL, Identifier=lambda name: name))
        connection = MagicMock()
        connect = MagicMock(return_value=connection)
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        progress = {}
        with patch.dict(sys.modules, {'psycopg': module}), patch.object(rehearsal.recovery, 'identity') as identity:
            database = rehearsal.create_database(connect, 'PRIVATE', progress)
        self.assertRegex(database, rehearsal.DATABASE)
        self.assertEqual(progress['database'], database)
        self.assertEqual(connect.call_args.kwargs['dbname'], 'sentinel')
        identity.assert_called_once_with(cursor, database='sentinel', user='sentinel_admin', admin=True)
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(len(statements), 3)
        self.assertIn('ALLOW_CONNECTIONS false', statements[0])
        self.assertIn('REVOKE ALL', statements[1])
        self.assertIn('FROM PUBLIC', statements[1])
        self.assertIn('ALLOW_CONNECTIONS true', statements[2])
        self.assertTrue(all(database in statement for statement in statements))

    def test_final_schema_check_rejects_extra_tables_or_rows(self):
        cursor = MagicMock()
        columns = [(table, column) for table, names in rehearsal.TABLE_COLUMNS.items() for column in names]
        cursor.fetchall.return_value = columns
        cursor.fetchone.return_value = (0,)
        rehearsal.empty_schema(cursor)
        cursor.fetchall.return_value = columns + [('other_table', 'id')]
        with self.assertRaises(repository.AccessReviewHistoryError):
            rehearsal.empty_schema(cursor)
        cursor.fetchall.return_value = columns
        cursor.fetchone.return_value = (1,)
        with self.assertRaises(repository.AccessReviewHistoryError):
            rehearsal.empty_schema(cursor)

    def test_cli_blocks_digest_mismatch_before_password_database_or_psycopg_import(self):
        output = StringIO()
        with patch.object(rehearsal.recovery, 'runtime_guard'), \
             patch.object(simulation, 'read_history', return_value=self.prepared()), \
             patch.object(rehearsal.recovery, 'admin_password') as password, \
             patch.object(rehearsal, 'create_database') as create, redirect_stdout(output):
            result = rehearsal.main(['--expected-digest', '0' * 64])
        self.assertEqual(result, 1)
        password.assert_not_called()
        create.assert_not_called()
        report = json.loads(output.getvalue())
        self.assertEqual(report['etapa'], 'conferencia_fontes')
        self.assertFalse(report['jobs_executados'])
        self.assertNotIn('PRIVATE', output.getvalue())

    def test_success_only_reports_complete_payload_and_empty_isolated_authority(self):
        progress = {}
        name = 'sentinel_access_review_rehearsal_20261218_120000_001'
        cursor = MagicMock()
        cursor.fetchone.return_value = ('sentinel_collector',)
        connection = MagicMock()
        connection.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor
        factory = object()

        def exercise(prepared, given_factory, validator, verify):
            self.assertIs(given_factory, factory)
            validator(cursor)
            self.assertTrue(verify())

        with patch.object(rehearsal, 'create_database', return_value=name), \
             patch.object(rehearsal, 'prepare_schema'), patch.object(rehearsal, 'identity'), \
             patch.object(rehearsal, 'rollback_factory', return_value=factory), \
             patch.object(rehearsal, 'exercise', side_effect=exercise), \
             patch.object(simulation, 'read_history', return_value=self.prepared()), \
             patch.object(rehearsal, 'connect_admin', return_value=connection), \
             patch.object(rehearsal, 'empty_schema') as empty, \
             patch.object(rehearsal.recovery, 'begin_read'):
            report = rehearsal.rehearse(None, 'PRIVATE', self.prepared(), Path('unused'), progress)
        empty.assert_called_once_with(cursor)
        self.assertTrue(report['rollback_confirmado'])
        self.assertFalse(report['commit_dados_executado'])
        self.assertFalse(report['backend_alterado'])
        self.assertFalse(report['automate_acionado'])
        self.assertEqual(report['jobs'], 1)
        self.assertNotIn('PRIVATE', json.dumps(report))
        self.assertIn(('SET LOCAL ROLE sentinel_collector',), [call.args for call in cursor.execute.call_args_list])


if __name__ == '__main__':
    unittest.main()
