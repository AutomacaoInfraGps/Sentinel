from contextlib import contextmanager
from copy import deepcopy
import json
import math
from pathlib import Path
import unittest
from unittest.mock import patch

from services import regional_structure_repository as repository
from services import regional_structure_write_guard as guard


def sample():
    return {'regionais': {'REG_TESTE': {'nome': 'Synthetic', 'uf': 'XX',
        'servidores': [{'id': 's1', 'nome': 'Synthetic server', 'ip': '192.0.2.1', 'usuario': 'synthetic',
                        'senha': {'credential_ref': 'regionals/test/servers/s1/senha'},
                        'ultima_verificacao': '2026-12-14T10:00:00'}],
        'links': [{'id': 'l1', 'nome': 'Synthetic link'}],
        'links_internet_auto': [], 'campo_preservado': {'itens': [3, 1, 2]}}},
        'configuracao': {'credential_storage': 'vault-v1',
                         'ultima_atualizacao': '2026-12-14T10:01:00'}, 'campo_raiz': [True, None]}


class DatabaseFailure(RuntimeError):
    sqlstate = '23505'


class Model:
    """Transactional model, not a PostgreSQL execution test."""
    def __init__(self):
        self.row = None
        self.calls = []
        self.commits = 0
        self.rollbacks = 0
        self.commit_failure = False
        self.corrupt_return = False

    @contextmanager
    def connection(self, *, read_only):
        self.calls.append(read_only)
        cursor = Cursor(deepcopy(self.row), read_only)
        cursor.corrupt_return = self.corrupt_return
        try:
            yield cursor
            if self.commit_failure:
                raise RuntimeError('PRIVATE DRIVER DETAIL')
            self.row = cursor.row
            self.commits += 1
        except Exception:
            self.rollbacks += 1
            raise


class Cursor:
    def __init__(self, row, read_only):
        self.row, self.result, self.read_only = row, None, read_only
        self.corrupt_return = False

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        if sql == guard.ISOLATION_SQL:
            self.result = ('read committed',)
            return
        if sql == guard.LOCK_SQL:
            return
        if sql.startswith('SET '):
            return
        if sql == repository.READ_SQL:
            self.result = deepcopy(self.row)
            return
        if self.read_only:
            raise AssertionError('Write on read-only connection')
        if sql.startswith('INSERT '):
            if self.row is not None:
                raise DatabaseFailure('PRIVATE DRIVER DETAIL')
            self.row = (1, 1, json.loads(params[0]))
        elif sql.startswith('UPDATE '):
            if self.row is None or self.row[1] != params[1]:
                self.result = None
                return
            self.row = (1, self.row[1] + 1, json.loads(params[0]))
        else:
            raise AssertionError('Unexpected SQL')
        self.result = deepcopy(self.row)
        if self.corrupt_return:
            self.result = (1, self.result[1], {'regionais': {}})

    def fetchone(self):
        return self.result


class RegionalStructureRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.identity = patch('services.operational_postgres._identity')
        self.identity.start()
        self.addCleanup(self.identity.stop)
        self.projection = patch.object(repository, '_synchronize_servers')
        self.projection_mock = self.projection.start()
        self.addCleanup(self.projection.stop)
        self.db = Model()
        self.repo = repository.RegionalStructureRepository(connection_factory=self.db.connection)

    def test_roundtrip_preserves_unknown_fields_dates_and_list_order(self):
        original = sample()
        result = self.repo.initialize(original)
        self.assertEqual(result.payload, original)
        self.assertEqual(self.repo.read().payload, original)
        self.assertEqual(result.revision, 1)
        self.assertEqual(self.db.calls, [False, True])
        self.assertNotIn('192.0.2.1', repr(result))

    def test_snapshot_and_input_are_detached(self):
        original = sample()
        result = self.repo.initialize(original)
        original['regionais'].clear()
        result.payload['regionais'].clear()
        self.assertEqual(self.repo.read().payload, sample())

    def test_uninitialized_read_does_not_return_empty_success(self):
        with self.assertRaises(repository.RegionalStructureError) as error:
            self.repo.read()
        self.assertEqual(error.exception.code, 'nao_inicializado')
        self.assertEqual(self.db.commits, 0)

    def test_reinitialization_never_overwrites(self):
        self.repo.initialize(sample())
        with self.assertRaises(repository.RegionalStructureError) as error:
            self.repo.initialize({'regionais': {}, 'configuracao': sample()['configuracao']})
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(self.repo.read().payload, sample())

    def test_stale_monitor_snapshot_cannot_erase_operator_change(self):
        self.repo.initialize(sample())
        operator = self.repo.read()
        monitor = self.repo.read()
        operator.payload['regionais']['REG_TESTE']['nome'] = 'Operator edit'
        saved = self.repo.save(operator.payload, expected_revision=operator.revision)
        self.assertEqual(saved.revision, 2)
        monitor.payload['regionais']['REG_TESTE']['links_internet_auto'] = [{'id': 'auto1'}]
        with self.assertRaises(repository.RegionalStructureError) as error:
            self.repo.save(monitor.payload, expected_revision=monitor.revision)
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(self.repo.read().payload, operator.payload)

    def test_fresh_update_preserves_other_sections(self):
        self.repo.initialize(sample())
        snapshot = self.repo.read()
        snapshot.payload['regionais']['REG_TESTE']['links_internet_auto'] = [{'id': 'auto1'}]
        result = self.repo.save(snapshot.payload, expected_revision=snapshot.revision)
        self.assertEqual(result.payload['regionais']['REG_TESTE']['servidores'],
                         sample()['regionais']['REG_TESTE']['servidores'])

    def test_commit_failure_does_not_report_success_or_fallback(self):
        self.repo.initialize(sample())
        self.db.commit_failure = True
        with self.assertRaises(repository.RegionalStructureError) as error:
            self.repo.save({'regionais': {}, 'configuracao': sample()['configuracao']}, expected_revision=1)
        self.assertEqual(error.exception.code, 'indisponivel')
        self.assertNotIn('PRIVATE', str(error.exception))
        self.assertEqual(self.db.row[1], 1)

    def test_return_mismatch_rolls_back(self):
        self.db.corrupt_return = True
        with self.assertRaises(repository.RegionalStructureError):
            self.repo.initialize(sample())
        self.assertIsNone(self.db.row)
        self.assertEqual(self.db.rollbacks, 1)

    def test_plaintext_credentials_are_rejected_before_connecting(self):
        for field in repository.SECRET_FIELDS:
            payload = sample()
            payload['extension'] = {field.upper(): 'PRIVATE_VALUE'}
            with self.subTest(field=field), self.assertRaises(repository.RegionalStructureError) as error:
                self.repo.initialize(payload)
            self.assertNotIn('PRIVATE_VALUE', str(error.exception))
        self.assertEqual(self.db.calls, [])

    def test_bad_references_are_not_normalized_or_resolved(self):
        for value in ({'credential_ref': ' bad '}, {'credential_ref': ''},
                      {'credential_ref': 'ok', 'password': 'PRIVATE'}, {'credential_ref': 1}):
            payload = sample()
            payload['regionais']['REG_TESTE']['servidores'][0]['senha'] = value
            with self.subTest(value=value), self.assertRaises(repository.RegionalStructureError):
                self.repo.initialize(payload)
        self.assertEqual(self.db.calls, [])

    def test_invalid_structures_do_not_connect(self):
        for value in (None, [], {}, {'regionais': []}, {'regionais': {' code': {}}},
                      {'regionais': {'REG': {'links': None}}},
                      {'regionais': {'REG': {'servidores': [{'id': 's'}, {'id': 's'}]}}},
                      {'regionais': {}, 'x': math.nan}, {'regionais': {}, 'x': (1, 2)},
                      {'regionais': {}, 'x': '\x00'}):
            with self.subTest(value=value), self.assertRaises(repository.RegionalStructureError):
                self.repo.initialize(value)
        self.assertEqual(self.db.calls, [])

    def test_invalid_revision_is_rejected_before_sql(self):
        for revision in (True, 0, -1, '1', None, repository.MAX_REVISION):
            with self.subTest(revision=revision), self.assertRaises(repository.RegionalStructureError):
                self.repo.save(sample(), expected_revision=revision)
        self.assertEqual(self.db.calls, [])

    def test_revision_at_storage_limit_is_readable_but_not_incremented(self):
        self.db.row = (1, repository.MAX_REVISION, sample())
        self.assertEqual(self.repo.read().revision, repository.MAX_REVISION)
        with self.assertRaises(repository.RegionalStructureError):
            self.repo.save(sample(), expected_revision=repository.MAX_REVISION)
        self.assertEqual(self.db.calls, [True])

    def test_empty_catalog_is_explicit_not_a_read_failure(self):
        payload = {'regionais': {}, 'configuracao': sample()['configuracao']}
        self.repo.initialize(payload)
        self.assertEqual(self.repo.read().payload, payload)

    def test_deep_or_large_payload_is_rejected(self):
        payload = {'regionais': {}, 'x': 'a' * 8_000_001}
        with self.assertRaises(repository.RegionalStructureError):
            self.repo.initialize(payload)
        for _ in range(34):
            payload = {'regionais': {}, 'child': payload}
        with self.assertRaises(repository.RegionalStructureError):
            self.repo.initialize(payload)
        self.assertEqual(self.db.calls, [])

    def test_default_connection_refuses_other_machines_without_connecting(self):
        with patch.dict('os.environ', {'COMPUTERNAME': 'NOT_RIGEL'}), \
                patch('services.operational_postgres.connect_collector') as connect:
            with self.assertRaises(repository.RegionalStructureError):
                repository.RegionalStructureRepository().read()
        connect.assert_not_called()

    def test_connection_failure_is_not_an_empty_catalog(self):
        def unavailable(**kwargs):
            raise RuntimeError('PRIVATE CONNECTION DETAIL')
        repo = repository.RegionalStructureRepository(connection_factory=unavailable)
        with self.assertRaises(repository.RegionalStructureError) as error:
            repo.read()
        self.assertEqual(error.exception.code, 'indisponivel')
        self.assertNotIn('PRIVATE', str(error.exception))

    def test_schema_is_restricted_and_does_not_modify_existing_catalogs(self):
        path = Path(__file__).resolve().parents[2] / 'scripts/database/sql/039_regional_structure_repository.sql'
        sql = path.read_text(encoding='utf-8')
        self.assertIn('FROM PUBLIC, sentinel_reader, sentinel_api', sql)
        self.assertIn('GRANT UPDATE (estrutura,revisao,atualizado_em)', sql)
        self.assertNotIn('GRANT DELETE', sql)
        self.assertNotIn('ALTER TABLE', sql)
        self.assertNotIn('IF NOT EXISTS', sql)


if __name__ == '__main__':
    unittest.main()
