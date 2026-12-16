from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import unittest
from unittest.mock import patch

from services import vpn_observation_repository as repository
from tests.unit.vpn_observation_source_test import group, record, NOW


class Duplicate(RuntimeError):
    sqlstate = '23505'


class Model:
    def __init__(self):
        self.row, self.sql, self.calls = None, [], []
        self.identity = ('sentinel', 'sentinel_collector', 5433)
        self.fail_commit = self.corrupt_return = False
        self.stored_at = NOW

    @contextmanager
    def connection(self, *, read_only):
        self.calls.append(read_only)
        cursor = Cursor(self, read_only)
        yield cursor
        if self.fail_commit:
            raise RuntimeError('PRIVATE_COMMIT_ERROR')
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
        if sql == "SELECT pg_catalog.current_setting('transaction_isolation')":
            self.result = ('read committed',)
            return
        if sql == 'SELECT pg_catalog.pg_advisory_xact_lock(1179995906,48)':
            return
        if sql.startswith('SELECT current_database()'):
            self.result = self.model.identity
            return
        if sql in (repository.READ_SQL, repository.READ_SQL + ' FOR UPDATE'):
            self.result = deepcopy(self.row)
            return
        if sql == repository.PUBLISHED_SQL:
            self.result = (*deepcopy(self.row), self.model.stored_at) if self.row else None
            return
        if self.read_only:
            raise AssertionError('Write in read-only transaction')
        if sql.startswith('INSERT INTO operacional.vpn_observation_runtime'):
            if self.row is not None:
                raise Duplicate('PRIVATE_DRIVER_ERROR')
            self.row = (1, 1, json.loads(params[0]))
        elif sql.startswith('UPDATE operacional.vpn_observation_runtime'):
            if self.row is None or self.row[1] != params[1]:
                self.result = None
                return
            self.row = (1, self.row[1] + 1, json.loads(params[0]))
        else:
            raise AssertionError('Unexpected SQL')
        self.result = (1, 1, {'source': 'mapa', 'records': []}) if self.model.corrupt_return else deepcopy(self.row)

    def fetchone(self):
        return self.result


def newer(**changes):
    return record(coletado_em=(NOW - timedelta(seconds=1)).isoformat(), **changes)


class VPNObservationRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.db = Model()
        self.repo = repository.VPNObservationRepository(connection_factory=self.db.connection,
            projection_writer=lambda *_args, **_kw: None)

    def initialize(self, data=None, verify=lambda: True):
        return self.repo.initialize(group() if data is None else data, verify_source=verify)

    def test_whole_group_roundtrip_preserves_comments_derived_fields_order_and_unbound_records(self):
        data = group([record(ip='', descricao='PRIVATE_DESCRIPTION', ultima_atualizacao_mapa='2026-12-16T10:00:00'),
                      record(tunel='SECOND', regional='SEM_REGIONAL')])
        before = deepcopy(data)
        saved = self.initialize(data)
        data.clear()
        saved.payload.clear()
        self.assertEqual(self.repo.read().payload, before)
        self.assertEqual(self.db.calls, [False, True])
        self.assertNotIn('PRIVATE', '\n'.join(self.db.sql))

    def test_cas_and_idempotence_do_not_overwrite_a_concurrent_collection(self):
        self.initialize()
        self.assertEqual(self.repo.save(group(), expected_revision=1).revision, 1)
        result = self.repo.save(group([newer(status='offline')]), expected_revision=1)
        self.assertEqual(result.revision, 2)
        with self.assertRaises(repository.VPNObservationError):
            self.repo.save(group([newer()]), expected_revision=1)
        self.assertEqual(self.repo.read().payload, result.payload)

    def test_older_or_contradictory_same_collection_and_context_switch_are_rejected(self):
        self.initialize()
        for data in (group([record(coletado_em=(NOW - timedelta(days=1)).isoformat())]),
                     group([record(status='offline')]), group([record(interface='NEW')]),
                     group([newer(device='OTHER_DEVICE')]), group([])):
            with self.subTest(), self.assertRaises(repository.VPNObservationError):
                self.repo.save(data, expected_revision=1)
        self.assertEqual(self.repo.read().revision, 1)

    def test_tunnel_absence_requires_newer_collection_of_same_context(self):
        self.initialize(group([record(), record(tunel='SECOND')]))
        with self.assertRaises(repository.VPNObservationError):
            self.repo.save(group([record()]), expected_revision=1)
        result = self.repo.save(group([newer()]), expected_revision=1)
        self.assertEqual(len(result.payload['records']), 1)

    def test_initialization_source_proof_duplicate_and_commit_failure_are_transactional(self):
        for verify in (lambda: False, lambda: None, lambda: 1):
            with self.assertRaises(repository.VPNObservationError):
                self.initialize(verify=verify)
            self.assertIsNone(self.db.row)
        self.db.fail_commit = True
        with self.assertRaises(repository.VPNObservationError) as error:
            self.initialize()
        self.assertNotIn('PRIVATE', str(error.exception))
        self.assertIsNone(self.db.row)
        self.db.fail_commit = False
        self.initialize()
        with self.assertRaises(repository.VPNObservationError):
            self.initialize()
        self.assertEqual(self.repo.read().revision, 1)

    def test_bad_return_invalid_data_and_revisions_do_not_commit(self):
        self.db.corrupt_return = True
        with self.assertRaises(repository.VPNObservationError):
            self.initialize()
        self.assertIsNone(self.db.row)
        self.db.corrupt_return = False
        for revision in (True, 0, None, '1', repository.MAX_REVISION):
            with self.assertRaises(repository.VPNObservationError):
                self.repo.save(group(), expected_revision=revision)
        with self.assertRaises(repository.VPNObservationError):
            self.initialize(group([record(password='PRIVATE_SECRET')]))
        self.assertIsNone(self.db.row)

    def test_identity_runtime_and_secret_guards(self):
        self.db.identity = ('wrong_database', 'sentinel_collector', 5433)
        with self.assertRaises(repository.VPNObservationError):
            self.initialize()
        self.assertIsNone(self.db.row)
        for host, mode in (('OTHER', 'production'), ('RIGEL', 'hml')):
            with patch.dict('os.environ', {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch('services.operational_postgres.connect_collector') as connect:
                with self.assertRaises(repository.VPNObservationError):
                    repository.VPNObservationRepository().read()
                connect.assert_not_called()

    def test_persistence_time_is_not_a_collection_time_and_schema_is_private(self):
        self.initialize()
        published = self.repo.read_published()
        self.assertEqual(published.stored_at, NOW)
        self.assertEqual(published.payload, group())
        ddl = (Path(__file__).resolve().parents[2] / 'scripts/database/sql/048_vpn_observation_repository.sql').read_text(encoding='utf-8')
        self.assertIn('FROM PUBLIC, sentinel_reader, sentinel_api', ddl)
        self.assertIn('GRANT UPDATE (grupo,revisao,atualizado_em)', ddl)
        self.assertNotIn('DELETE', ddl)
        self.assertNotIn('ALTER ROLE', ddl)
