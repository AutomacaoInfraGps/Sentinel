from contextlib import redirect_stdout
from io import StringIO
import json
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from scripts.database import rehearse_switch_update_jobs as rehearsal
from services.switch_update_jobs_repository import SwitchJobsError

DATABASE = 'sentinel_restorecheck_20261217_185606010571'


class SwitchUpdateJobsRehearsalTest(unittest.TestCase):
    def test_only_generated_isolated_database_names_are_allowed_before_connection(self):
        for value in ('sentinel', 'postgres', 'aegis', DATABASE + ';DROP', 'sentinel_restorecheck_20261217'):
            connect = Mock()
            with self.assertRaises(SwitchJobsError):
                rehearsal.connect_admin(connect, value, 'PRIVATE')
            connect.assert_not_called()
        self.assertEqual(rehearsal.isolated_database(DATABASE), DATABASE)

    def test_identity_requires_private_admin_owned_copy(self):
        cursor = Mock()
        with patch.object(rehearsal.recovery, 'identity'):
            for value in (('sentinel_admin', True), ('sentinel_owner', False)):
                cursor.fetchone.return_value = value
                with self.assertRaises(SwitchJobsError):
                    rehearsal.identity(cursor, DATABASE)
            cursor.fetchone.return_value = ('sentinel_admin', False)
            rehearsal.identity(cursor, DATABASE)

    def test_schema_absent_and_empty_schema_are_distinct_and_partial_or_populated_is_blocked(self):
        cursor = Mock()
        cursor.fetchall.return_value = []
        self.assertEqual(rehearsal.schema_state(cursor), 'ausente')
        cursor.fetchall.return_value = [('switch_update_jobs', 'id')]
        with self.assertRaises(SwitchJobsError):
            rehearsal.schema_state(cursor)
        cursor.fetchall.return_value = [(table, col) for table, cols in rehearsal.TABLE_COLUMNS.items() for col in cols]
        cursor.fetchone.side_effect = [(True,), (0,), (0,), (0,), (0,)]
        self.assertEqual(rehearsal.schema_state(cursor), 'vazio_compativel')
        cursor.fetchone.side_effect = [(True,), (1,)]
        with self.assertRaises(SwitchJobsError):
            rehearsal.schema_state(cursor)

    def test_rehearsal_connection_always_rolls_back_and_closes_without_commit(self):
        connection = MagicMock()
        connection.autocommit = False
        connection.cursor.return_value.__enter__.return_value.fetchone.return_value = (8,)
        checks = {'counter': False}
        connect = Mock(return_value=connection)
        factory = rehearsal.rollback_factory(connect, DATABASE, 'SECRET_PRIVATE', 7, checks)
        with factory(read_only=False):
            pass
        self.assertTrue(checks['counter'])
        connection.commit.assert_not_called()
        connection.rollback.assert_called_once_with()
        connection.close.assert_called_once_with()
        self.assertEqual(connect.call_args.kwargs['dbname'], DATABASE)
        self.assertFalse(connect.call_args.kwargs['autocommit'])

    def test_body_failure_still_rolls_back_without_counter_probe(self):
        connection = MagicMock()
        connection.autocommit = False
        checks = {'counter': False}
        factory = rehearsal.rollback_factory(Mock(return_value=connection), DATABASE, 'PRIVATE', 7, checks)
        with self.assertRaises(RuntimeError):
            with factory(read_only=False):
                raise RuntimeError('PRIVATE')
        connection.rollback.assert_called_once_with()
        connection.close.assert_called_once_with()
        connection.commit.assert_not_called()
        connection.cursor.assert_not_called()
        self.assertFalse(checks['counter'])

    def test_autocommit_or_wrong_counter_blocks_a_success_report(self):
        for autocommit, counter in ((True, (8,)), (False, (7,))):
            connection = MagicMock()
            connection.autocommit = autocommit
            connection.cursor.return_value.__enter__.return_value.fetchone.return_value = counter
            factory = rehearsal.rollback_factory(Mock(return_value=connection), DATABASE, 'PRIVATE', 7, {})
            with self.assertRaises(SwitchJobsError):
                with factory(read_only=False):
                    pass
            connection.commit.assert_not_called()
            connection.rollback.assert_called_once_with()
            connection.close.assert_called_once_with()

    def test_dpapi_verifier_is_ephemeral_and_validates_every_technical_username(self):
        protector = SimpleNamespace(protect=lambda value: value.encode(), unprotect=lambda value: value.decode())
        prepared = SimpleNamespace(usernames=(('ref1', 'USER_PRIVATE'), ('ref2', 'OTHER_PRIVATE')))
        verify = rehearsal.reference_verifier(prepared, protector)
        self.assertTrue(verify(('ref1', 'ref2')))
        self.assertFalse(verify(('ref1',)))
        self.assertFalse(verify(('ref1', 'ref3')))
        protector.unprotect = lambda value: 'WRONG_PRIVATE'
        self.assertFalse(verify(('ref1', 'ref2')))

    def test_cli_production_target_is_rejected_without_asking_for_password(self):
        with patch.object(rehearsal.recovery, 'runtime_guard'), \
                patch.object(rehearsal.recovery, 'admin_password') as password, redirect_stdout(StringIO()):
            self.assertEqual(rehearsal.main(['--isolated-db', 'sentinel']), 1)
        password.assert_not_called()

    def test_cli_preserves_safe_stage_and_sqlstate_without_messages_or_password(self):
        error = RuntimeError('SQL_PRIVATE PASSWORD_PRIVATE')
        error.sqlstate = '42501'
        def fail(*args, **kwargs):
            args[-1]['stage'] = 'ddl_isolado'
            raise error
        driver = SimpleNamespace(connect=Mock())
        with patch.dict('sys.modules', {'psycopg': driver}), \
                patch.object(rehearsal.recovery, 'runtime_guard'), \
                patch.object(rehearsal.recovery, 'admin_password', return_value='SECRET_PRIVATE') as password, \
                patch.object(rehearsal.simulation, 'read_history'), \
                patch.object(rehearsal, 'JobsMachineProtector'), patch.object(rehearsal, 'rehearse', side_effect=fail), \
                redirect_stdout(StringIO()) as output:
            self.assertEqual(rehearsal.main(['--isolated-db', DATABASE]), 1)
        result = json.loads(output.getvalue())
        self.assertEqual(result['etapa'], 'ddl_isolado')
        self.assertEqual(result['sqlstate'], '42501')
        self.assertNotIn('PRIVATE', output.getvalue())
        password.assert_called_once_with(gui=True)

    def test_active_source_is_rejected_before_password_or_database_connection(self):
        with patch.object(rehearsal.recovery, 'runtime_guard'), \
                patch.object(rehearsal.simulation, 'read_history', side_effect=SwitchJobsError('fonte_ativa')), \
                patch.object(rehearsal.recovery, 'admin_password') as password, redirect_stdout(StringIO()) as output:
            self.assertEqual(rehearsal.main(['--isolated-db', DATABASE]), 1)
        password.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())['etapa'], 'leitura_fonte')


if __name__ == '__main__':
    unittest.main()
