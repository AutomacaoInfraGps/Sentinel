from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from services import admin_baseline_repository as repository


def sample():
    return {'__fortimanager__': ['Admin', 'admin'], '__fortianalyzer__': [],
            'DEVICE_PRIVATE': ['DOMAIN\\account', 'conta_\u00e9'], 'device_private': ['Admin']}


class Duplicate(RuntimeError):
    sqlstate = '23505'


class Model:
    def __init__(self):
        self.row = None
        self.calls = []
        self.sql = []
        self.identity = ('sentinel', 'sentinel_collector', 5433)
        self.fail_commit = False
        self.corrupt_return = False

    @contextmanager
    def connection(self, *, read_only):
        self.calls.append(read_only)
        cursor = Cursor(self, read_only)
        yield cursor
        if self.fail_commit:
            raise RuntimeError('PRIVATE_DRIVER_DETAIL')
        self.row = cursor.row


class Cursor:
    def __init__(self, model, read_only):
        self.model, self.read_only = model, read_only
        self.row, self.result = deepcopy(model.row), None

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql, params=None):
        self.model.sql.append(sql)
        if sql.startswith('SET '):
            return
        if sql.startswith('SELECT current_database()'):
            self.result = self.model.identity
            return
        if 'operacional.admin_baseline_runtime' not in sql:
            raise AssertionError('Only the approval authority may be used')
        if sql == repository.READ_SQL:
            self.result = deepcopy(self.row)
            return
        if self.read_only:
            raise AssertionError('Write attempted during read')
        if sql.startswith('INSERT '):
            if self.row is not None:
                raise Duplicate('PRIVATE_DEVICE')
            self.row = (1, 1, json.loads(params[0]))
        elif sql.startswith('UPDATE '):
            if self.row is None or self.row[0] != 1 or self.row[1] != params[1]:
                self.result = None
                return
            self.row = (1, self.row[1] + 1, json.loads(params[0]))
        else:
            raise AssertionError('Unexpected query')
        self.result = deepcopy(self.row)
        if self.model.corrupt_return:
            self.result = (1, self.row[1], {})

    def fetchone(self):
        return self.result


class AdminBaselineRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.db = Model()
        self.repo = repository.AdminBaselineRepository(connection_factory=self.db.connection)

    def test_exact_devices_accounts_case_unicode_and_list_order_are_preserved(self):
        result = self.repo.initialize(sample())
        self.assertEqual(result.payload, sample())
        self.assertEqual(self.repo.read().payload, sample())
        self.assertEqual(self.db.calls, [False, True])
        self.assertNotIn('PRIVATE', repr(result))

    def test_input_and_return_values_do_not_alias_stored_document(self):
        original = sample()
        saved = self.repo.initialize(original)
        original.clear()
        saved.payload.clear()
        self.assertEqual(self.repo.read().payload, sample())

    def test_missing_authority_is_not_a_confirmed_empty_baseline(self):
        with self.assertRaises(repository.AdminBaselineError) as error:
            self.repo.read()
        self.assertEqual(error.exception.code, 'nao_inicializado')
        self.repo.initialize({})
        self.assertEqual(self.repo.read().payload, {})

    def test_duplicate_initialization_never_replaces_approvals(self):
        self.repo.initialize(sample())
        with self.assertRaises(repository.AdminBaselineError) as error:
            self.repo.initialize({})
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(self.repo.read().payload, sample())

    def test_concurrent_approval_and_removal_cannot_silently_overwrite_each_other(self):
        self.repo.initialize(sample())
        approve, remove = self.repo.read(), self.repo.read()
        approve.payload['DEVICE_PRIVATE'].append('NEW_PRIVATE')
        self.repo.save(approve.payload, expected_revision=approve.revision)
        remove.payload['__fortimanager__'].remove('Admin')
        with self.assertRaises(repository.AdminBaselineError) as error:
            self.repo.save(remove.payload, expected_revision=remove.revision)
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(self.repo.read().payload, approve.payload)

    def test_removal_from_one_device_never_removes_same_name_from_another(self):
        self.repo.initialize(sample())
        current = self.repo.read()
        current.payload['__fortimanager__'].remove('Admin')
        saved = self.repo.save(current.payload, expected_revision=current.revision)
        self.assertEqual(saved.revision, 2)
        self.assertEqual(saved.payload['device_private'], ['Admin'])
        self.assertEqual(saved.payload['__fortimanager__'], ['admin'])

    def test_failed_commit_does_not_report_success_or_change_approvals(self):
        self.repo.initialize(sample())
        self.db.fail_commit = True
        with self.assertRaises(repository.AdminBaselineError) as error:
            self.repo.save({}, expected_revision=1)
        self.assertEqual(error.exception.code, 'indisponivel')
        self.assertNotIn('PRIVATE', str(error.exception))
        self.assertEqual(self.db.row, (1, 1, sample()))

    def test_source_change_and_corrupted_return_abort_initialization(self):
        for callback in (lambda: False, lambda: (_ for _ in ()).throw(RuntimeError('PRIVATE'))):
            with self.assertRaises(repository.AdminBaselineError):
                self.repo.initialize(sample(), verify_source=callback)
            self.assertIsNone(self.db.row)
        self.db.corrupt_return = True
        with self.assertRaises(repository.AdminBaselineError):
            self.repo.initialize(sample())
        self.assertIsNone(self.db.row)

    def test_invalid_or_duplicate_accounts_are_rejected_without_normalizing(self):
        for payload in ([], None, {'': []}, {' DEVICE': []}, {'DEVICE': 'admin'},
                        {'DEVICE': {}}, {'DEVICE': [None]}, {'DEVICE': [True]},
                        {'DEVICE': [' admin']}, {'DEVICE': ['admin', 'admin']},
                        {'DEVICE': [{'credential_ref': 'PRIVATE'}]}, {'DEVICE': ['a\x00b']},
                        {'DEVICE': ['x' * 241]}):
            with self.subTest(payload=payload), self.assertRaises(repository.AdminBaselineError):
                self.repo.initialize(payload)
        self.assertEqual(self.db.calls, [])

    def test_invalid_revision_and_oversized_document_do_not_connect(self):
        for revision in (None, True, 0, -1, '1', repository.MAX_REVISION):
            with self.assertRaises(repository.AdminBaselineError):
                self.repo.save(sample(), expected_revision=revision)
        accounts = [str(i).zfill(6) + 'x' * 234 for i in range(34000)]
        with self.assertRaises(repository.AdminBaselineError):
            self.repo.initialize({'DEVICE': accounts})
        self.assertEqual(self.db.calls, [])

    def test_invalid_database_rows_are_never_returned_as_approvals(self):
        for row in ((2, 1, {}), (True, 1, {}), (1, True, {}), (1, 0, {}),
                    (1, 1, []), (1, 1, {'DEVICE': ['a', 'a']})):
            self.db.row = row
            with self.assertRaises(repository.AdminBaselineError):
                self.repo.read()

    def test_wrong_identity_is_rejected_before_writes(self):
        self.db.identity = ('OTHER', 'sentinel_collector', 5433)
        with self.assertRaises(repository.AdminBaselineError):
            self.repo.initialize(sample())
        self.assertIsNone(self.db.row)
        self.assertFalse(any(sql.startswith('INSERT ') for sql in self.db.sql))

    def test_default_runtime_guard_precedes_credential_access(self):
        for host, mode in (('OTHER', 'production'), ('RIGEL', 'hml')):
            with patch.dict('os.environ', {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch('services.operational_postgres.connect_collector') as connect, \
                    self.assertRaises(repository.AdminBaselineError):
                repository.AdminBaselineRepository().read()
            connect.assert_not_called()

    def test_repository_never_reads_observations_json_or_equipment(self):
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('No files')), \
                patch.object(Path, 'read_text', side_effect=AssertionError('No files')), \
                patch('core.secret_store.JsonSecretStore', side_effect=AssertionError('No vault')):
            self.repo.initialize(sample())
            self.repo.read()
        statements = [sql for sql in self.db.sql if not sql.startswith('SET ')
                      and not sql.startswith('SELECT current_database()')]
        self.assertTrue(all('operacional.admin_baseline_runtime' in sql for sql in statements))

    def test_schema_is_private_and_does_not_modify_legacy_baseline_or_observations(self):
        sql = (Path(__file__).resolve().parents[2] /
               'scripts/database/sql/041_admin_baseline_repository.sql').read_text(encoding='utf-8')
        self.assertIn('FROM PUBLIC, sentinel_reader, sentinel_api', sql)
        self.assertIn('GRANT UPDATE (baseline,revisao,atualizado_em)', sql)
        for forbidden in ('GRANT DELETE', 'ALTER TABLE', 'baseline_admins_aprovada', 'contas_admins_observadas'):
            self.assertNotIn(forbidden, sql)


if __name__ == '__main__':
    unittest.main()
