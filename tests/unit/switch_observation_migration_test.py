from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import migrate_switch_observation as migration
from services.switch_observation_repository import SwitchObservationError
from tests.unit.switch_observation_repository_test import Model, Cursor
from tests.unit.switch_observation_source_test import sample, encode

DB = 'sentinel_switch_observation_rehearsal_20261216_090000_001'


class SwitchObservationMigrationTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=migration.ROOT, prefix='.test-switch-rehearsal-')
        self.addCleanup(temporary.cleanup)
        self.source = Path(temporary.name) / 'synthetic.json'
        self.source.write_bytes(encode(sample()))
        self.enterContext(patch.object(migration.storage, 'SOURCE_PATH', self.source))
        self.enterContext(patch.object(migration.storage, 'enabled', return_value=False))
        self.db = Model()
        self.enterContext(patch.object(migration.repository, '_project_normalized'))
        self.db.identity = (DB, 'sentinel_collector', 5433)
        self.connections = []
        self.enterContext(patch.object(migration, 'allowed_runtime', return_value=True))

    def connect(self, *, read_only=False):
        cursor = Cursor(self.db, read_only)
        cursor.autocommit = False
        cursor.rollback_count = cursor.close_count = 0
        def rollback():
            cursor.rollback_count += 1
        def close():
            cursor.close_count += 1
        cursor.rollback, cursor.close = rollback, close
        self.connections.append(cursor)
        return cursor

    def run_cli(self, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            status = migration.main(['--source', str(self.source), *args])
        return status, json.loads(output.getvalue())

    def test_default_simulation_has_no_sql_and_checks_source_stability(self):
        with patch.object(migration.repository, 'SwitchObservationRepository') as repo:
            status, report = self.run_cli()
            self.assertEqual(status, 0)
            self.assertEqual(report['digest_carga'], migration.build_snapshot(self.source.read_bytes()).digest)
            self.assertFalse(report['postgresql_acessado'])
            repo.assert_not_called()
        with patch.object(migration, '_read', side_effect=[encode(sample()), b'{}']):
            status, report = self.run_cli()
        self.assertEqual(status, 1)
        self.assertNotIn('digest_carga', report)

    def test_rehearsal_real_repository_always_rolls_back_closes_and_never_retains_row(self):
        repo = migration.rehearsal_repository(DB, connection_factory=self.connect)
        result = repo.initialize(sample())
        self.assertEqual(result.payload, sample())
        self.assertEqual(self.connections[-1].rollback_count, 1)
        self.assertEqual(self.connections[-1].close_count, 1)
        self.assertIsNone(self.db.row)
        self.assertFalse(migration.inspect_database(repo)['autoridade_inicializada'])

    def test_failed_source_or_wrong_sql_identity_still_rolls_back_and_closes(self):
        repo = migration.rehearsal_repository(DB, connection_factory=self.connect)
        for identity in ((DB, 'other', 5433), ('sentinel', 'sentinel_collector', 5433),
                         (DB, 'sentinel_collector', 5432)):
            self.db.identity = identity
            with self.assertRaises(SwitchObservationError):
                repo.initialize(sample())
            self.assertEqual(self.connections[-1].rollback_count, 1)
            self.assertEqual(self.connections[-1].close_count, 1)
        self.db.identity = (DB, 'sentinel_collector', 5433)
        with self.assertRaises(SwitchObservationError):
            repo.initialize(sample(), verify_source=lambda: False)
        self.assertIsNone(self.db.row)

    def test_autocommit_and_nonisolated_name_are_rejected(self):
        for database in ('sentinel', 'postgres', DB + '_wrong', None):
            with self.assertRaises(SwitchObservationError):
                migration.rehearsal_repository(database, connection_factory=self.connect)
        self.assertEqual(self.connections, [])
        def autocommit(**kwargs):
            cursor = self.connect(**kwargs)
            cursor.autocommit = True
            return cursor
        with self.assertRaises(SwitchObservationError):
            migration.rehearsal_repository(DB, connection_factory=autocommit).initialize(sample())
        self.assertEqual(self.connections[-1].rollback_count, 1)
        self.assertEqual(self.connections[-1].close_count, 1)

    def test_wrong_host_or_digest_fails_before_connecting_and_apply_requires_confirmations(self):
        with patch.object(migration, 'allowed_runtime', return_value=False), \
                patch.object(migration, 'rehearsal_repository') as factory:
            self.assertEqual(self.run_cli('--rehearse-db', DB)[0], 1)
            factory.assert_not_called()
        with patch.object(migration, 'rehearsal_repository') as factory:
            self.assertEqual(self.run_cli('--rehearse-db', DB, '--expected-digest', '0' * 64)[0], 1)
            factory.assert_not_called()
        with patch.object(migration.repository, 'SwitchObservationRepository') as factory:
            self.assertEqual(self.run_cli('--apply')[0], 1)
            factory.assert_not_called()

    def test_apply_requires_stopped_web_and_source_proof_before_commit(self):
        self.db.identity = ('sentinel', 'sentinel_collector', 5433)
        repo = migration.repository.SwitchObservationRepository(connection_factory=self.db.connection)
        digest = migration.build_snapshot(self.source.read_bytes()).digest
        args = ['--apply', '--expected-digest', digest, '--writers-stopped', '--runtime-account-confirmed']
        with patch.object(migration.repository, 'SwitchObservationRepository', return_value=repo), \
                patch('scripts.database.migrate_vm_runtime.require_stopped_web') as stopped:
            status, report = self.run_cli(*args)
            self.assertEqual(status, 0)
            self.assertTrue(report['commit_executado'])
            self.assertEqual(self.db.row[2], sample())
            stopped.assert_called_once()

    def test_apply_commit_failure_reports_uncertainty_without_confirming(self):
        self.db.identity = ('sentinel', 'sentinel_collector', 5433)
        self.db.fail_commit = True
        repo = migration.repository.SwitchObservationRepository(connection_factory=self.db.connection)
        digest = migration.build_snapshot(self.source.read_bytes()).digest
        with patch.object(migration.repository, 'SwitchObservationRepository', return_value=repo), \
                patch('scripts.database.migrate_vm_runtime.require_stopped_web'):
            status, report = self.run_cli('--apply', '--expected-digest', digest,
                '--writers-stopped', '--runtime-account-confirmed')
        self.assertEqual(status, 1)
        self.assertTrue(report['resultado_de_commit_incerto_possivel'])
        self.assertNotIn('PRIVATE', json.dumps(report))
        self.assertIsNone(self.db.row)

    def test_database_only_read_does_not_require_source_and_empty_is_distinct_from_failure(self):
        self.db.identity = ('sentinel', 'sentinel_collector', 5433)
        repo = migration.repository.SwitchObservationRepository(connection_factory=self.db.connection)
        with patch.object(migration.repository, 'SwitchObservationRepository', return_value=repo):
            self.source.unlink()
            status, report = self.run_cli('--check-database')
            self.assertEqual(status, 0)
            self.assertTrue(report['destino_vazio'])
            self.assertFalse(report['cadastro_json_lido'])
            self.db.identity = ('other', 'sentinel_collector', 5433)
            self.assertEqual(self.run_cli('--check-database')[0], 1)

    def test_cli_rehearsal_requires_rollback_and_identical_private_fingerprint(self):
        repo = migration.rehearsal_repository(DB, connection_factory=self.connect)
        digest = migration.build_snapshot(self.source.read_bytes()).digest
        for fingerprints, expected in (([b'same', b'same'], 0), ([b'before', b'after'], 1)):
            with patch.object(migration, 'rehearsal_repository', return_value=repo), \
                    patch.object(migration, '_legacy_fingerprint', side_effect=fingerprints):
                status, report = self.run_cli('--rehearse-db', DB, '--expected-digest', digest)
            self.assertEqual(status, expected)
            self.assertNotIn('PRIVATE', json.dumps(report))
            self.assertIsNone(self.db.row)
            if expected == 0:
                self.assertTrue(report['rollback_confirmado'])
                self.assertFalse(report['commit_executado'])
            else:
                self.assertEqual(report['etapa'], 'conferencia_rollback')

    def test_nonempty_isolated_authority_never_initializes_again(self):
        self.db.row = (1, 1, sample())
        repo = migration.rehearsal_repository(DB, connection_factory=self.connect)
        original = deepcopy(self.db.row)
        digest = migration.build_snapshot(self.source.read_bytes()).digest
        with patch.object(migration, 'rehearsal_repository', return_value=repo), \
                patch.object(migration, '_legacy_fingerprint') as fingerprint:
            status, report = self.run_cli('--rehearse-db', DB, '--expected-digest', digest)
        self.assertEqual(status, 1)
        fingerprint.assert_not_called()
        self.assertEqual(self.db.row, original)
