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
        self.projection = {'source': True, 'devices': {}, 'approved': {}, 'hash': None,
                           'marker': 'original', 'observations': ['UNCHANGED_PRIVATE']}
        self.fail_projection = False
        self.corrupt_projection = False
        self.reverse_order = False

    @contextmanager
    def connection(self, *, read_only):
        self.calls.append(read_only)
        cursor = Cursor(self, read_only)
        yield cursor
        if self.fail_commit:
            raise RuntimeError('PRIVATE_DRIVER_DETAIL')
        self.row = cursor.row
        self.projection = cursor.projection


class Cursor:
    def __init__(self, model, read_only):
        self.model, self.read_only = model, read_only
        self.row, self.result = deepcopy(model.row), None
        self.projection = deepcopy(model.projection)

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
        if sql == 'SELECT pg_try_advisory_xact_lock(%s,%s)':
            self.result = (True,)
            return
        if sql.startswith('SELECT current_database()'):
            self.result = self.model.identity
            return
        if 'operacional.admin_baseline_runtime' not in sql:
            self.project(sql, params)
            return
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

    def fetchall(self):
        return list(reversed(self.result)) if self.model.reverse_order else self.result

    def project(self, sql, params):
        p = self.projection
        if sql.startswith(('INSERT', 'UPDATE')) and (self.read_only or self.model.fail_projection):
            raise RuntimeError('PRIVATE_PROJECTION_FAILURE')
        if sql.startswith('SELECT id FROM operacional.fontes_monitor_admins'):
            self.result = ('sentinel_admin_monitor',) if p['source'] else None
        elif sql.startswith('SELECT baseline_sha256'):
            self.result = (p['hash'],)
        elif sql.startswith('SELECT chave_dispositivo,usuario'):
            self.result = sorted(key for key, active in p['approved'].items() if active)
            if self.model.corrupt_projection:
                self.result.append(('EXTRA_PRIVATE', 'ACCOUNT'))
        elif sql.startswith('SELECT chave_dispositivo FROM'):
            self.result = sorted((key,) for key, row in p['devices'].items() if row['active'] and row['baseline'])
        elif sql.startswith('UPDATE operacional.dispositivos_monitor_admins SET presente_na_baseline=false'):
            for row in p['devices'].values():
                if row['cache'] and row['active']:
                    row['baseline'] = False
        elif sql.startswith('UPDATE operacional.dispositivos_monitor_admins SET presente_na_fonte=false'):
            for key, row in p['devices'].items():
                if not row['cache'] and key not in params[1]:
                    row['active'] = False
        elif sql.startswith('INSERT INTO operacional.dispositivos_monitor_admins'):
            row = p['devices'].setdefault(params[1], {'cache': False, 'kind': params[3], 'binding': params[4]})
            row.update(baseline=True, active=True)
        elif sql.startswith('UPDATE operacional.baseline_admins_aprovada'):
            p['approved'] = dict.fromkeys(p['approved'], False)
        elif sql.startswith('INSERT INTO operacional.baseline_admins_aprovada'):
            p['approved'][params[1:]] = True
        elif sql.startswith('UPDATE operacional.fontes_monitor_admins'):
            p['hash'] = params[0]
        elif sql.startswith('UPDATE operacional.sincronizacoes_monitor_admins'):
            p['marker'] = params[0]
        else:
            raise AssertionError('Unexpected projection query: ' + sql)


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
        projection = deepcopy(self.db.projection)
        self.db.fail_commit = True
        with self.assertRaises(repository.AdminBaselineError) as error:
            self.repo.save({}, expected_revision=1)
        self.assertEqual(error.exception.code, 'indisponivel')
        self.assertNotIn('PRIVATE', str(error.exception))
        self.assertEqual(self.db.row, (1, 1, sample()))
        self.assertEqual(self.db.projection, projection)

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
                      and not sql.startswith('SELECT current_database()')
                      and sql != 'SELECT pg_try_advisory_xact_lock(%s,%s)']
        self.assertFalse(any('contas_admins_observadas' in sql or 'divergencias_monitor_admins' in sql
                             for sql in statements))
        self.assertEqual(self.db.projection['observations'], ['UNCHANGED_PRIVATE'])

    def test_projection_failure_or_verification_mismatch_rolls_back_authority_too(self):
        self.repo.initialize(sample())
        original = deepcopy((self.db.row, self.db.projection))
        for flag in ('fail_projection', 'corrupt_projection'):
            setattr(self.db, flag, True)
            with self.assertRaises(repository.AdminBaselineError):
                self.repo.save({'NEW_DEVICE': ['account']}, expected_revision=1)
            self.assertEqual((self.db.row, self.db.projection), original)
            setattr(self.db, flag, False)

    def test_empty_lists_and_removed_devices_keep_history_without_observed_inference(self):
        self.repo.initialize(sample())
        before = deepcopy(self.db.projection)
        saved = self.repo.save({'NEW_DEVICE': []}, expected_revision=1)
        self.assertEqual(self.repo.read().payload, {'NEW_DEVICE': []})
        self.assertEqual(saved.revision, 2)
        self.assertTrue(self.db.projection['devices']['NEW_DEVICE']['baseline'])
        self.assertFalse(self.db.projection['devices']['DEVICE_PRIVATE']['active'])
        self.assertFalse(any(self.db.projection['approved'].values()))
        self.assertNotEqual(self.db.projection['marker'], before['marker'])
        self.assertEqual(self.db.projection['observations'], before['observations'])
        self.repo.save({}, expected_revision=2)
        self.assertEqual(self.repo.read().payload, {})

    def test_existing_device_metadata_and_collection_times_are_not_replaced_by_approval(self):
        metadata = {'cache': True, 'kind': 'fortigate', 'binding': 'unico', 'regional': 'REG_PRIVATE',
                    'baseline': False, 'active': True, 'last_valid': 'original', 'offline': True}
        self.db.projection['devices']['DEVICE_PRIVATE'] = deepcopy(metadata)
        self.repo.initialize(sample())
        expected = dict(metadata, baseline=True)
        self.assertEqual(self.db.projection['devices']['DEVICE_PRIVATE'], expected)
        self.repo.save({}, expected_revision=1)
        self.assertEqual(self.db.projection['devices']['DEVICE_PRIVATE'], metadata)
        marker_updates = [sql for sql in self.db.sql if sql.startswith('UPDATE operacional.sincronizacoes_monitor_admins')]
        self.assertTrue(marker_updates)
        self.assertTrue(all('lido_em' not in sql and 'sincronizado_em' not in sql for sql in marker_updates))

    def test_projection_comparison_is_independent_of_database_text_collation(self):
        self.db.reverse_order = True
        self.repo.initialize(sample())
        self.assertEqual(self.repo.read().payload, sample())
        self.repo.save({'A': ['Admin', 'admin', 'conta_\u00e9'], 'a': []}, expected_revision=1)
        self.assertEqual(self.repo.read().payload, {'A': ['Admin', 'admin', 'conta_\u00e9'], 'a': []})

    def test_missing_normalized_source_prevents_initialization_and_projection_divergence_blocks_read(self):
        self.db.projection['source'] = False
        with self.assertRaises(repository.AdminBaselineError):
            self.repo.initialize(sample())
        self.assertIsNone(self.db.row)
        self.db.projection['source'] = True
        self.repo.initialize(sample())
        self.db.projection['hash'] = 'invalid'
        with self.assertRaises(repository.AdminBaselineError):
            self.repo.read()

    def test_schema_is_private_and_does_not_modify_legacy_baseline_or_observations(self):
        sql = (Path(__file__).resolve().parents[2] /
               'scripts/database/sql/041_admin_baseline_repository.sql').read_text(encoding='utf-8')
        self.assertIn('FROM PUBLIC, sentinel_reader, sentinel_api', sql)
        self.assertIn('GRANT UPDATE (baseline,revisao,atualizado_em)', sql)
        for forbidden in ('GRANT DELETE', 'ALTER TABLE', 'baseline_admins_aprovada', 'contas_admins_observadas'):
            self.assertNotIn(forbidden, sql)


if __name__ == '__main__':
    unittest.main()
