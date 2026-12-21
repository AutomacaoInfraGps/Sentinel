from contextlib import contextmanager
from copy import deepcopy
import json
import math
from pathlib import Path
import unittest
from unittest.mock import patch

from services import switch_firmware_inventory_repository as repository


def sample():
    return [{'host': '192.0.2.1', 'switch_name': 'PRIVATE_SWITCH', 'regional': 'PRIVATE_REGION',
             'ip_address': '192.0.2.1', 'model': 'LONG MODEL', 'current_version': 'v1',
             'checked_at_utc': '2026-12-16T10:00:00Z', 'source': 'bulk_webui'}]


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
        if sql == "SELECT pg_catalog.current_setting('transaction_isolation')":
            self.result = ('read committed',)
            return
        if sql == 'SELECT pg_catalog.pg_advisory_xact_lock(1179995906,50)':
            return
        if sql.startswith('SELECT current_database()'):
            self.result = self.model.identity
            return
        if sql in (repository.READ_SQL, repository.READ_SQL + ' FOR UPDATE'):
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


class FirmwareInventoryRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.db = Model()
        self.repo = repository.FirmwareInventoryRepository(connection_factory=self.db.connection)

    def initialize(self, payload=None, callback=lambda: True):
        return self.repo.initialize(sample() if payload is None else payload, verify_source=callback)

    def test_initial_roundtrip_preserves_native_values_without_display_fields_or_aliasing(self):
        payload = sample()
        payload[0]['model'] += ' '
        before = deepcopy(payload)
        result = self.initialize(payload)
        self.assertEqual(result.revision, 1)
        self.assertEqual(self.repo.read().payload, before)
        self.assertNotIn('PRIVATE', repr(result))
        payload.clear()
        result.payload.clear()
        self.assertEqual(self.repo.read().payload, before)
        self.assertNotIn('PRIVATE', '\n'.join(self.db.sql))
        self.assertTrue(self.db.calls[-1])

    def test_missing_initialization_is_not_a_confirmed_empty_inventory(self):
        with self.assertRaises(repository.FirmwareInventoryError) as result:
            self.repo.read()
        self.assertEqual(result.exception.code, 'nao_inicializado')
        with self.assertRaises(repository.FirmwareInventoryError):
            self.repo.record_identity(sample()[0])
        self.assertIsNone(self.db.row)

    def test_initialization_never_overwrites_and_requires_true_source_confirmation(self):
        for callback in (lambda: False, lambda: None, lambda: 1):
            with self.assertRaises(repository.FirmwareInventoryError):
                self.initialize(callback=callback)
            self.assertIsNone(self.db.row)
        self.initialize()
        before = deepcopy(self.db.row)
        with self.assertRaises(repository.FirmwareInventoryError):
            self.initialize()
        self.assertEqual(self.db.row, before)

    def test_per_host_write_preserves_longer_model_but_accepts_new_version_and_consultation(self):
        self.initialize()
        incoming = dict(sample()[0], model='X', current_version='v2',
                        checked_at_utc='2026-12-16T11:00:00Z')
        result = self.repo.record_identity(incoming)
        self.assertEqual(result.revision, 2)
        self.assertEqual(result.payload[0]['model'], 'LONG MODEL')
        self.assertEqual(result.payload[0]['current_version'], 'v2')
        self.assertEqual(result.payload[0]['checked_at_utc'], incoming['checked_at_utc'])
        incoming['model'] = 'NEW MODEL OF EQUAL LENGTH'
        incoming['checked_at_utc'] = '2026-12-16T12:00:00Z'
        self.assertEqual(self.repo.record_identity(incoming).payload[0]['model'], incoming['model'])

    def test_independent_hosts_are_preserved_without_name_ip_or_case_merging(self):
        self.initialize()
        for host in ('PRIVATE_HOST', 'private_host'):
            self.repo.record_identity(dict(sample()[0], host=host))
        result = self.repo.read()
        self.assertEqual(result.revision, 3)
        self.assertEqual([row['host'] for row in result.payload], ['192.0.2.1', 'PRIVATE_HOST', 'private_host'])
        self.repo.record_identity(dict(sample()[0], checked_at_utc='2026-12-16T12:00:00Z', current_version='v2'))
        self.assertEqual(self.repo.read().payload[1:], result.payload[1:])
        self.assertIn(repository.READ_SQL + ' FOR UPDATE', self.db.sql)

    def test_idempotent_replay_does_not_advance_revision_and_regressive_or_conflicting_time_fails(self):
        self.initialize()
        self.assertEqual(self.repo.record_identity(sample()[0]).revision, 1)
        self.assertEqual(self.repo.record_identity(dict(sample()[0], model='X')).revision, 1)
        before = deepcopy(self.db.row)
        for incoming in (dict(sample()[0], checked_at_utc='2026-12-15T10:00:00Z'),
                         dict(sample()[0], current_version='v2')):
            with self.assertRaises(repository.FirmwareInventoryError):
                self.repo.record_identity(incoming)
            self.assertEqual(self.db.row, before)

    def test_failed_commit_or_corrupt_readback_preserves_previous_inventory(self):
        self.initialize()
        before = deepcopy(self.db.row)
        incoming = dict(sample()[0], checked_at_utc='2026-12-16T12:00:00Z')
        for key in ('commit_failure', 'corrupt_return'):
            setattr(self.db, key, True)
            with self.assertRaises(repository.FirmwareInventoryError) as error:
                self.repo.record_identity(incoming)
            self.assertNotIn('PRIVATE', str(error.exception))
            self.assertEqual(self.db.row, before)
            setattr(self.db, key, False)

    def test_invalid_secrets_empty_unknown_or_naive_records_fail_before_sql(self):
        for payload in ([], {}, [dict(sample()[0], password='PRIVATE_SECRET')],
                        [dict(sample()[0], checked_at_utc='2026-12-16T12:00:00')],
                        sample() + sample()):
            with self.assertRaises(repository.FirmwareInventoryError):
                self.initialize(payload)
        self.assertEqual(self.db.calls, [])

    def test_production_default_refuses_wrong_runtime_before_connecting(self):
        for environment in ({'COMPUTERNAME': 'OTHER'},
                            {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'homologacao'}):
            with patch.dict('os.environ', environment), patch('services.operational_postgres.connect_collector') as connect:
                with self.assertRaises(repository.FirmwareInventoryError):
                    repository.FirmwareInventoryRepository().read()
                connect.assert_not_called()

    def test_sql_schema_is_private_versioned_and_cannot_delete_or_replace_jobs(self):
        path = Path(__file__).resolve().parents[2] / 'scripts/database/sql/050_switch_firmware_inventory_repository.sql'
        ddl = path.read_text(encoding='utf-8')
        for required in ('sentinel_switch_firmware_rehearsal_', 'IS DISTINCT FROM 5433',
                         'E:/Sentinel/PostgreSQL/data', 'SET LOCAL ROLE sentinel_owner',
                         'REVOKE ALL', 'GRANT SELECT, INSERT', 'GRANT UPDATE (registros,revisao,atualizado_em)'):
            self.assertIn(required, ddl)
        for forbidden in ('GRANT DELETE', 'DROP ', 'TRUNCATE ', 'scheduled_updates', 'sqlite', 'ALTER ROLE'):
            self.assertNotIn(forbidden, ddl)


if __name__ == '__main__':
    unittest.main()
