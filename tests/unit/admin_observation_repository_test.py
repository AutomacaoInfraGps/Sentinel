from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from services import admin_observation_repository as repository
from tests.unit.admin_observation_source_test import sample as source_sample


def sample():
    payload = source_sample()
    payload['admin_eventos'] = [{'msg': 'PRIVATE_EVENT', 'timestamp': 1760000000}]
    return payload


class Duplicate(RuntimeError):
    sqlstate = '23505'


class Model:
    def __init__(self):
        self.row = None
        self.sql = []
        self.calls = []
        self.identity = ('sentinel', 'sentinel_collector', 5433)
        self.fail_commit = False
        self.corrupt_return = False
        self.lock_available = True
        self.stored_at = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)

    @contextmanager
    def connection(self, *, read_only):
        self.calls.append(read_only)
        cursor = Cursor(self, read_only)
        yield cursor
        if self.fail_commit:
            raise RuntimeError('PRIVATE_DRIVER_DETAIL')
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
        if sql.startswith('SELECT current_database()'):
            self.result = self.model.identity
            return
        if sql.startswith('SELECT pg_try_advisory_xact_lock'):
            self.result = (self.model.lock_available,)
            return
        if sql == repository.READ_SQL:
            self.result = deepcopy(self.row)
            return
        if sql == repository.PUBLISHED_SQL:
            self.result = (*deepcopy(self.row), self.model.stored_at) if self.row is not None else None
            return
        if self.read_only:
            raise AssertionError('Write during read')
        if sql.startswith('INSERT INTO operacional.admin_observation_runtime'):
            if self.row is not None:
                raise Duplicate('PRIVATE_DEVICE')
            self.row = (1, 1, json.loads(params[0]))
        elif sql.startswith('UPDATE operacional.admin_observation_runtime'):
            if self.row is None or self.row[0] != 1 or self.row[1] != params[1]:
                self.result = None
                return
            self.row = (1, self.row[1] + 1, json.loads(params[0]))
        else:
            raise AssertionError('Unexpected SQL')
        self.result = (1, self.row[1], {'dispositivos': {}}) if self.model.corrupt_return else deepcopy(self.row)

    def fetchone(self):
        return self.result


class AdminObservationRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.db = Model()
        self.repo = repository.AdminObservationRepository(connection_factory=self.db.connection)

    def test_round_trip_preserves_partial_queries_pending_lists_dates_and_order(self):
        payload = sample()
        device = payload['dispositivos']['PRIVATE_DEVICE']
        device['admins'] = ['Case', 'case', 'Case', ' spaced ', 'unicode_\u00e9']
        device['sem_permissao'] = None
        payload['admin_eventos'] = [
            {'timestamp': 1760000000, 'usuario_op': 'PRIVATE_USER', 'acao': 'edit', 'msg': 'PRIVATE_MSG'},
            {'timestamp': '2026-12-15 08:00:00', 'objeto': 'PRIVATE_TARGET'}]
        snapshot = self.repo.initialize(payload)
        self.assertEqual(self.repo.read().payload, payload)
        self.assertNotIn('PRIVATE', repr(snapshot))
        device['admins'].clear()
        snapshot.payload['dispositivos'].clear()
        self.assertEqual(len(self.repo.read().payload['dispositivos']['PRIVATE_DEVICE']['admins']), 5)
        self.assertEqual(self.db.calls, [False, True, True])

    def test_no_authority_and_explicit_empty_are_distinct(self):
        with self.assertRaises(repository.AdminObservationError) as error:
            self.repo.read()
        self.assertEqual(error.exception.code, 'nao_inicializado')
        self.repo.initialize({'dispositivos': {}})
        self.assertEqual(self.repo.read().payload, {'dispositivos': {}})

    def test_missing_fields_stay_missing_and_null_flags_stay_null(self):
        payload = {'dispositivos': {'A': {'tipo': 'fortimanager', 'admins': [], 'offline': None}}}
        self.repo.initialize(payload)
        self.assertEqual(self.repo.read().payload, payload)

    def test_concurrent_or_duplicate_publications_do_not_overwrite(self):
        self.repo.initialize(sample())
        with self.assertRaises(repository.AdminObservationError):
            self.repo.initialize({'dispositivos': {}})
        first, second = self.repo.read(), self.repo.read()
        first.payload['total_disp'] = 99
        self.repo.save(first.payload, expected_revision=first.revision)
        with self.assertRaises(repository.AdminObservationError) as error:
            self.repo.save(second.payload, expected_revision=second.revision)
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(self.repo.read().payload['total_disp'], 99)

    def test_commit_failure_and_invalid_return_do_not_confirm_success(self):
        self.repo.initialize(sample())
        self.db.fail_commit = True
        with self.assertRaises(repository.AdminObservationError) as error:
            self.repo.save({'dispositivos': {}}, expected_revision=1)
        self.assertNotIn('PRIVATE', str(error.exception))
        self.assertEqual(self.db.row, (1, 1, sample()))
        self.db.fail_commit = False
        self.db.corrupt_return = True
        with self.assertRaises(repository.AdminObservationError):
            self.repo.save(sample(), expected_revision=1)
        self.assertEqual(self.db.row, (1, 1, sample()))

    def test_initialization_rechecks_source_before_commit_and_rolls_back(self):
        for callback in (lambda: False, lambda: (_ for _ in ()).throw(RuntimeError('PRIVATE'))):
            with self.assertRaises(repository.AdminObservationError):
                self.repo.initialize(sample(), verify_source=callback)
            self.assertIsNone(self.db.row)

    def test_invalid_payloads_unknown_fields_and_secret_fields_fail_before_connection(self):
        invalid = [None, [], {}, {'dispositivos': []}, {'dispositivos': {'A': None}}]
        for path, field, value in (
                ('root', 'password', 'PRIVATE'), ('device', 'credential_ref', 'PRIVATE'),
                ('device', 'admins', None), ('device', 'novos', {}),
                ('device', 'admins', [1]), ('device', 'nome', '\ud800'),
                ('device', 'nome', 'A\x00B'), ('device', 'nome', 'x' * 4001),
                ('device', 'offline', 0), ('device', 'tipo', []),
                ('root', 'total_disp', True), ('root', 'total_disp', -1),
                ('root', 'admin_eventos', [{'password': 'PRIVATE'}]),
                ('root', 'admin_eventos', [{'timestamp': True}]),
                ('root', 'admin_eventos', [{'msg': {}}])):
            payload = sample()
            target = payload if path == 'root' else payload['dispositivos']['PRIVATE_DEVICE']
            target[field] = value
            invalid.append(payload)
        invalid.append({'dispositivos': {1: {'tipo': 'fortigate', 'admins': []}}})
        payload = sample()
        payload['dispositivos']['PRIVATE_DEVICE']['consulta_valida'] = True
        invalid.append(payload)
        for payload in invalid:
            with self.subTest(payload_type=type(payload).__name__), self.assertRaises(repository.AdminObservationError):
                self.repo.initialize(payload)
        self.assertEqual(self.db.calls, [])

    def test_invalid_revision_size_and_callback_fail_before_connection(self):
        for revision in (None, True, 0, -1, '1', repository.MAX_REVISION):
            with self.assertRaises(repository.AdminObservationError):
                self.repo.save(sample(), expected_revision=revision)
        with self.assertRaises(repository.AdminObservationError):
            self.repo.initialize(sample(), verify_source=True)
        with self.assertRaises(repository.AdminObservationError):
            self.repo.initialize({'dispositivos': {}, 'admin_eventos': [{'msg': 'x' * 16000}] * 1100})
        self.assertEqual(self.db.calls, [])

    def test_persistence_time_is_aware_and_not_used_as_collection_time(self):
        with self.assertRaises(repository.AdminObservationError):
            self.repo.read_published()
        self.repo.initialize(sample())
        snapshot = self.repo.read_published()
        self.assertEqual(snapshot.stored_at, self.db.stored_at)
        self.assertEqual(snapshot.payload['atualizado_em'], sample()['atualizado_em'])
        self.db.stored_at = datetime(2026, 12, 15)
        with self.assertRaises(repository.AdminObservationError):
            self.repo.read_published()

    def test_identity_and_runtime_guards_precede_real_credential_access(self):
        self.db.identity = ('other', 'sentinel_collector', 5433)
        with self.assertRaises(repository.AdminObservationError):
            self.repo.initialize(sample())
        self.assertIsNone(self.db.row)
        for host, mode in (('OTHER', 'production'), ('RIGEL', 'hml')):
            with patch.dict('os.environ', {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch('services.operational_postgres.connect_collector') as connect:
                with self.assertRaises(repository.AdminObservationError):
                    repository.AdminObservationRepository().read()
                connect.assert_not_called()

    def test_no_baseline_shadow_files_vault_or_equipment_access(self):
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('No files')), \
                patch.object(Path, 'read_text', side_effect=AssertionError('No files')), \
                patch('core.secret_store.JsonSecretStore', side_effect=AssertionError('No vault')):
            self.repo.initialize(sample())
            self.repo.read()
        self.assertTrue(all('PRIVATE' not in sql for sql in self.db.sql))
        self.assertFalse(any('baseline' in sql or 'monitor_admins' in sql for sql in self.db.sql))

    def test_schema_is_private_and_does_not_change_legacy_or_approval_tables(self):
        ddl = (Path(__file__).resolve().parents[2] /
               'scripts/database/sql/044_admin_observation_repository.sql').read_text(encoding='utf-8')
        self.assertIn('FROM PUBLIC, sentinel_reader, sentinel_api', ddl)
        self.assertIn('GRANT UPDATE (relatorio,revisao,atualizado_em)', ddl)
        self.assertIn("relatorio ? 'dispositivos'", ddl)
        for forbidden in ('GRANT DELETE', 'ALTER TABLE', 'baseline', 'CREATE ROLE', 'UPDATE operacional.'):
            self.assertNotIn(forbidden, ddl)


if __name__ == '__main__':
    unittest.main()
