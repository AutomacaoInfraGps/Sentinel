from contextlib import contextmanager
from copy import deepcopy
import json
import math
from pathlib import Path
import unittest
from unittest.mock import patch

from services import switch_metadata_repository as repository


def sample():
    return {'hostid:17': {'hostid': '17', 'host': 'PRIVATE_HOST', 'regional': 'REG_TEST',
                         'modelo': 'manual model', 'modelo_source': 'manual', 'local': 'rack',
                         'is_core': False, 'atualizado_em': '2026-12-14T10:00:00',
                         'extension': {'order': [3, 1, 2]}},
            'host:private_host': {'modelo': 'alternate', 'is_core': True},
            'LEGACY_KEY': {}}


class Duplicate(RuntimeError):
    sqlstate = '23505'


class Model:
    """Transactional SQL boundary model; never connects to a database."""
    def __init__(self):
        self.row = None
        self.calls = []
        self.sql = []
        self.identity = ('sentinel', 'sentinel_collector', 5433)
        self.commit_failure = False
        self.corrupt_return = False
        self.rollbacks = 0

    @contextmanager
    def connection(self, *, read_only):
        self.calls.append(read_only)
        cursor = Cursor(self, read_only)
        try:
            yield cursor
            if self.commit_failure:
                raise RuntimeError('PRIVATE_COMMIT_DETAIL')
            self.row = cursor.row
        except Exception:
            self.rollbacks += 1
            raise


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
        if sql == repository.READ_SQL:
            self.result = deepcopy(self.row)
            return
        if self.read_only:
            raise AssertionError('Write on read-only connection')
        if sql.startswith('INSERT '):
            if self.row is not None:
                raise Duplicate('PRIVATE_DRIVER_DETAIL')
            self.row = (1, 1, json.loads(params[0]))
        elif sql.startswith('UPDATE '):
            if self.row is None or self.row[0] != 1 or self.row[1] != params[1]:
                self.result = None
                return
            self.row = (1, self.row[1] + 1, json.loads(params[0]))
        else:
            raise AssertionError('Unexpected SQL')
        self.result = deepcopy(self.row)
        if self.model.corrupt_return:
            self.result = (1, self.row[1], {'other': {}})

    def fetchone(self):
        return self.result


class SwitchMetadataRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.db = Model()
        self.repo = repository.SwitchMetadataRepository(connection_factory=self.db.connection)

    def test_roundtrip_preserves_keys_aliases_unknown_fields_dates_and_false(self):
        original = sample()
        result = self.repo.initialize(original)
        self.assertEqual(result.payload, original)
        self.assertEqual(self.repo.read().payload, original)
        self.assertEqual(self.db.calls, [False, True])
        self.assertNotIn('PRIVATE_HOST', repr(result))
        self.assertEqual(result.revision, 1)

    def test_input_and_results_are_detached_from_stored_data(self):
        original = sample()
        result = self.repo.initialize(original)
        original.clear()
        result.payload.clear()
        self.assertEqual(self.repo.read().payload, sample())

    def test_missing_authority_is_not_a_confirmed_empty_catalog(self):
        with self.assertRaises(repository.SwitchMetadataError) as error:
            self.repo.read()
        self.assertEqual(error.exception.code, 'nao_inicializado')
        self.repo.initialize({})
        self.assertEqual(self.repo.read().payload, {})

    def test_initialization_is_unique_and_never_overwrites(self):
        self.repo.initialize(sample())
        with self.assertRaises(repository.SwitchMetadataError) as error:
            self.repo.initialize({})
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(self.repo.read().payload, sample())

    def test_stale_firmware_writer_cannot_erase_a_concurrent_manual_edit(self):
        self.repo.initialize(sample())
        manual, detector = self.repo.read(), self.repo.read()
        manual.payload['hostid:17']['local'] = 'new rack'
        self.repo.save(manual.payload, expected_revision=manual.revision)
        detector.payload['hostid:17']['modelo'] = 'detected'
        with self.assertRaises(repository.SwitchMetadataError) as error:
            self.repo.save(detector.payload, expected_revision=detector.revision)
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(self.repo.read().payload, manual.payload)

    def test_successful_update_preserves_unrelated_metadata_and_advances_revision(self):
        self.repo.initialize(sample())
        current = self.repo.read()
        current.payload['hostid:17']['local'] = 'new rack'
        saved = self.repo.save(current.payload, expected_revision=current.revision)
        self.assertEqual(saved.revision, 2)
        self.assertEqual(saved.payload['host:private_host'], sample()['host:private_host'])
        self.assertEqual(saved.payload['LEGACY_KEY'], {})

    def test_commit_failure_is_not_reported_as_success(self):
        self.repo.initialize(sample())
        self.db.commit_failure = True
        with self.assertRaises(repository.SwitchMetadataError) as error:
            self.repo.save({}, expected_revision=1)
        self.assertEqual(error.exception.code, 'indisponivel')
        self.assertNotIn('PRIVATE', str(error.exception))
        self.assertEqual(self.db.row[1], 1)

    def test_corrupted_return_and_source_changes_roll_back_initialization(self):
        self.db.corrupt_return = True
        with self.assertRaises(repository.SwitchMetadataError):
            self.repo.initialize(sample())
        self.assertIsNone(self.db.row)
        self.db.corrupt_return = False
        with self.assertRaises(repository.SwitchMetadataError):
            self.repo.initialize(sample(), verify_source=lambda: False)
        self.assertIsNone(self.db.row)
        def changed():
            raise RuntimeError('PRIVATE_SOURCE_DETAIL')
        with self.assertRaises(repository.SwitchMetadataError):
            self.repo.initialize(sample(), verify_source=changed)
        self.assertIsNone(self.db.row)

    def test_secrets_and_credential_references_are_rejected_recursively_before_sql(self):
        for name in repository.FORBIDDEN_FIELDS:
            payload = sample()
            payload['hostid:17']['extension'] = [{' ' + name.upper() + ' ': 'PRIVATE_SECRET'}]
            with self.subTest(name=name), self.assertRaises(repository.SwitchMetadataError) as error:
                self.repo.initialize(payload)
            self.assertEqual(error.exception.code, 'dados_invalidos')
            self.assertNotIn('PRIVATE_SECRET', str(error.exception))
        self.assertEqual(self.db.calls, [])

    def test_invalid_payloads_do_not_open_connection_or_coerce_core(self):
        values = [None, [], {'': {}}, {' host:one': {}}, {'host:one': []},
                  {'host:one': {'x': math.nan}}, {'host:one': {'x': math.inf}},
                  {'host:one': {'x': '\x00'}}, {'host:one': {'x': (1, 2)}}]
        values.extend({'host:one': {'is_core': value}} for value in (None, 0, 1, 'true'))
        for payload in values:
            with self.subTest(payload=payload), self.assertRaises(repository.SwitchMetadataError):
                self.repo.initialize(payload)
        self.assertEqual(self.db.calls, [])

    def test_payload_limits_and_invalid_revisions_are_checked_before_connecting(self):
        deep = {}
        for _ in range(34):
            deep = {'nested': deep}
        for payload in ({'large': {'x': 'x' * 8_000_001}}, deep):
            with self.assertRaises(repository.SwitchMetadataError):
                self.repo.initialize(payload)
        for revision in (True, 0, -1, '1', None, repository.MAX_REVISION):
            with self.assertRaises(repository.SwitchMetadataError):
                self.repo.save(sample(), expected_revision=revision)
        self.assertEqual(self.db.calls, [])

    def test_wrong_database_identity_cannot_read_or_write(self):
        self.db.identity = ('other', 'sentinel_collector', 5433)
        with self.assertRaises(repository.SwitchMetadataError):
            self.repo.initialize(sample())
        self.assertIsNone(self.db.row)
        self.assertFalse(any(sql.startswith('INSERT ') for sql in self.db.sql))

    def test_invalid_stored_versions_revisions_and_records_are_not_returned(self):
        for row in ((2, 1, {}), (True, 1, {}), (1, True, {}),
                    (1, 0, {}), (1, 1, []), (1, 1, {'host:x': {'is_core': 1}})):
            self.db.row = row
            with self.subTest(row=row), self.assertRaises(repository.SwitchMetadataError):
                self.repo.read()

    def test_corrupted_update_return_rolls_back_and_preserves_previous_payload(self):
        self.repo.initialize(sample())
        self.db.corrupt_return = True
        with self.assertRaises(repository.SwitchMetadataError):
            self.repo.save({}, expected_revision=1)
        self.assertEqual(self.db.row, (1, 1, sample()))

    def test_default_connection_refuses_nonproduction_before_credentials(self):
        for host, mode in (('OTHER', 'production'), ('RIGEL', 'hml')):
            with patch.dict('os.environ', {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch('services.operational_postgres.connect_collector') as connect:
                with self.assertRaises(repository.SwitchMetadataError):
                    repository.SwitchMetadataRepository().read()
                connect.assert_not_called()

    def test_no_files_vault_equipment_or_other_catalogs_are_used(self):
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('No files')), \
                patch.object(Path, 'read_text', side_effect=AssertionError('No files')), \
                patch('core.secret_store.JsonSecretStore', side_effect=AssertionError('No vault')):
            self.repo.initialize(sample())
            self.repo.read()
        statements = [sql for sql in self.db.sql if not sql.startswith('SET ')
                      and not sql.startswith('SELECT current_database()')]
        self.assertTrue(all('operacional.switch_metadata_runtime' in sql for sql in statements))

    def test_schema_is_private_and_does_not_modify_inventory_or_scheduler(self):
        sql = (Path(__file__).resolve().parents[2] /
               'scripts/database/sql/040_switch_metadata_repository.sql').read_text(encoding='utf-8')
        self.assertIn('FROM PUBLIC, sentinel_reader, sentinel_api', sql)
        self.assertIn('GRANT UPDATE (metadados,revisao,atualizado_em)', sql)
        self.assertNotIn('GRANT DELETE', sql)
        self.assertNotIn('ALTER TABLE', sql)
        self.assertNotIn('IF NOT EXISTS', sql)


if __name__ == '__main__':
    unittest.main()
