from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from services import switch_observation_repository as repository
from tests.unit.switch_observation_source_test import sample


class Duplicate(RuntimeError):
    sqlstate = '23505'


class Model:
    def __init__(self):
        self.row = None
        self.calls, self.sql = [], []
        self.identity = ('sentinel', 'sentinel_collector', 5433)
        self.fail_commit = self.corrupt_return = False
        self.stored_at = datetime.now(timezone.utc)

    @contextmanager
    def connection(self, *, read_only):
        self.calls.append(read_only)
        cursor = Cursor(self, read_only)
        yield cursor
        if self.fail_commit:
            raise RuntimeError('PRIVATE_COMMIT')
        self.row = deepcopy(cursor.row)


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
        if "current_setting('transaction_isolation')" in sql:
            self.result = ('read committed',)
            return
        if sql.startswith('SELECT pg_catalog.pg_advisory_xact_lock'):
            return
        if sql.startswith('SELECT current_database()'):
            self.result = self.model.identity
            return
        if sql in (repository.READ_SQL, repository.READ_SQL + ' FOR UPDATE'):
            self.result = deepcopy(self.row)
            return
        if sql == repository.PUBLISHED_SQL:
            self.result = (*deepcopy(self.row), self.model.stored_at) if self.row is not None else None
            return
        if self.read_only:
            raise AssertionError('Write during read')
        if sql.startswith('INSERT INTO operacional.switch_observation_runtime'):
            if self.row is not None:
                raise Duplicate('PRIVATE_DUPLICATE')
            self.row = (1, 1, json.loads(params[0]))
        elif sql == repository.UPDATE_SQL:
            if self.row is None or self.row[1] != params[1]:
                self.result = None
                return
            self.row = (1, self.row[1] + 1, json.loads(params[0]))
        else:
            raise AssertionError('Unexpected SQL')
        self.result = (1, 999, {}) if self.model.corrupt_return else deepcopy(self.row)

    def fetchone(self):
        return self.result


class SwitchObservationRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.db = Model()
        self.enterContext(patch.object(repository, '_project_normalized'))
        self.repo = repository.SwitchObservationRepository(connection_factory=self.db.connection)

    def test_whole_document_round_trip_preserves_text_list_order_null_and_naive_time(self):
        payload = sample()
        snapshot = self.repo.initialize(payload)
        self.assertEqual(snapshot.payload, payload)
        self.assertEqual(self.repo.read_published().stored_at, self.db.stored_at)
        self.assertNotIn('PRIVATE', repr(snapshot))
        payload.clear()
        snapshot.payload.clear()
        self.assertEqual(self.repo.read().payload, sample())

    def test_missing_authority_is_not_confirmed_empty_inventory(self):
        with self.assertRaises(repository.SwitchObservationError) as error:
            self.repo.read()
        self.assertEqual(error.exception.code, 'nao_inicializado')
        self.repo.initialize({})
        self.assertEqual(self.repo.read().payload, {})

    def test_partial_update_preserves_other_switches_and_renames_only_the_exact_identity(self):
        payload = sample()
        payload['SECOND'] = {'hostid': 54321, 'status': 'online'}
        self.repo.initialize(payload)
        updated = deepcopy(payload['PRIVATE_HOST'])
        updated['status'] = 'offline'
        result = self.repo.publish({'NEW_NAME': updated}, expected_revision=1, full_inventory=False)
        self.assertEqual(result.revision, 2)
        self.assertEqual(result.payload['SECOND'], payload['SECOND'])
        self.assertNotIn('PRIVATE_HOST', result.payload)
        self.assertEqual(result.payload['NEW_NAME']['hostid'], '12345')

    def test_full_inventory_preserves_local_only_and_does_not_preserve_absent_zabbix(self):
        payload = sample()
        payload['LOCAL'] = {'local_only': True, 'status': 'unknown'}
        self.repo.initialize(payload)
        result = self.repo.publish({'NEW': {'hostid': '54321'}}, expected_revision=1, full_inventory=True)
        self.assertEqual(set(result.payload), {'NEW', 'LOCAL'})
        self.assertEqual(result.payload['LOCAL'], payload['LOCAL'])

    def test_name_collision_cannot_replace_a_different_identity_in_partial_or_local_inventory(self):
        payload = sample()
        payload['LOCAL'] = {'local_only': True, 'status': 'unknown'}
        self.repo.initialize(payload)
        for name, full in (('PRIVATE_HOST', False), ('LOCAL', True)):
            with self.assertRaises(repository.SwitchObservationError):
                self.repo.publish({name: {'hostid': '999'}}, expected_revision=1, full_inventory=full)
            self.assertEqual(self.repo.read().payload, payload)

    def test_stale_collection_and_duplicate_initialization_never_overwrite(self):
        self.repo.initialize(sample())
        with self.assertRaises(repository.SwitchObservationError):
            self.repo.initialize(sample())
        self.repo.publish({'NEW': {'hostid': '777'}}, expected_revision=1, full_inventory=False)
        with self.assertRaises(repository.SwitchObservationError) as error:
            self.repo.publish(sample(), expected_revision=1, full_inventory=True)
        self.assertEqual(error.exception.code, 'conflito')
        self.assertIn('NEW', self.repo.read().payload)

    def test_disjoint_partial_updates_merge_but_same_identity_changes_conflict(self):
        initial = sample()
        initial['SECOND'] = {'hostid': '54321', 'status': 'online'}
        self.repo.initialize(initial)
        self.repo.publish_partial({'SECOND': {'hostid': '54321', 'status': 'offline'}}, expected_payload=initial)
        updated = deepcopy(initial['PRIVATE_HOST'])
        updated['status'] = 'offline'
        result = self.repo.publish_partial({'PRIVATE_HOST': updated}, expected_payload=initial)
        self.assertEqual(result.revision, 3)
        self.assertEqual(result.payload['SECOND']['status'], 'offline')
        with self.assertRaises(repository.SwitchObservationError):
            self.repo.publish_partial({'PRIVATE_HOST': initial['PRIVATE_HOST']}, expected_payload=initial)

    def test_projection_failure_rolls_back_authority(self):
        self.repo.initialize(sample())
        with patch.object(self.repo, '_projection_writer', side_effect=RuntimeError('PRIVATE')):
            with self.assertRaises(repository.SwitchObservationError):
                self.repo.publish({'NEW': {'hostid': '999'}}, expected_revision=1, full_inventory=False)
        self.assertEqual(self.db.row, (1, 1, sample()))

    def test_failed_commit_return_or_changed_source_does_not_confirm_or_commit(self):
        for callback in (lambda: False, lambda: (_ for _ in ()).throw(RuntimeError('PRIVATE_PATH'))):
            with self.assertRaises(repository.SwitchObservationError):
                self.repo.initialize(sample(), verify_source=callback)
            self.assertIsNone(self.db.row)
        self.repo.initialize(sample())
        for flag in ('fail_commit', 'corrupt_return'):
            setattr(self.db, flag, True)
            with self.assertRaises(repository.SwitchObservationError) as error:
                self.repo.publish({'OTHER': {'hostid': '888'}}, expected_revision=1, full_inventory=False)
            self.assertNotIn('PRIVATE', str(error.exception))
            self.assertEqual(self.db.row, (1, 1, sample()))
            setattr(self.db, flag, False)

    def test_invalid_input_and_revision_fail_before_connect(self):
        for payload in (None, [], {1: {'hostid': '1'}}, {'name': {'password': 'PRIVATE'}},
                        {'name': {'hostid': None}}, {'name': {'hostid': '1', 'local_only': 1}}):
            with self.assertRaises(repository.SwitchObservationError):
                self.repo.initialize(payload)
        for revision in (None, True, 0, -1, '1', repository.MAX_REVISION):
            with self.assertRaises(repository.SwitchObservationError):
                self.repo.publish(sample(), expected_revision=revision, full_inventory=True)
        with self.assertRaises(repository.SwitchObservationError):
            self.repo.publish(sample(), expected_revision=1, full_inventory=1)
        self.assertEqual(self.db.calls, [])

    def test_account_host_runtime_and_persistence_timestamp_are_checked(self):
        self.db.identity = ('other', 'sentinel_collector', 5433)
        with self.assertRaises(repository.SwitchObservationError):
            self.repo.initialize(sample())
        self.db.identity = ('sentinel', 'sentinel_collector', 5433)
        self.repo.initialize(sample())
        self.db.stored_at = datetime(2026, 12, 16)
        with self.assertRaises(repository.SwitchObservationError):
            self.repo.read_published()
        for host, mode in (('OTHER', 'production'), ('RIGEL', 'hml')):
            with patch.dict('os.environ', {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch('services.operational_postgres.connect_collector') as connect:
                with self.assertRaises(repository.SwitchObservationError):
                    repository.SwitchObservationRepository().read()
                connect.assert_not_called()

    def test_ddl_is_private_and_never_modifies_existing_inventory_or_jobs(self):
        ddl = (Path(__file__).resolve().parents[2] /
               'scripts/database/sql/046_switch_observation_repository.sql').read_text(encoding='utf-8')
        self.assertIn('FROM PUBLIC, sentinel_reader, sentinel_api', ddl)
        for forbidden in ('GRANT DELETE', 'ALTER TABLE', 'CREATE ROLE', 'UPDATE operacional.', 'sqlite'):
            self.assertNotIn(forbidden, ddl)
