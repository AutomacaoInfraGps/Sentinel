from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.database import migrate_unifi_observation as migration
from services import unifi_observation_repository as repository
from tests.unit.unifi_observation_source_test import sample, encode, NOW
from tests.unit.unifi_observation_repository_test import Model, Cursor

ROOT = Path(__file__).resolve().parents[2]
DATABASE = 'sentinel_unifi_observation_rehearsal_20261217_100000_001'


class UniFiObservationMigrationTest(unittest.TestCase):
    def test_freeze_preserves_entire_snapshot_without_overwriting_or_changing_source(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            live = Path(directory) / 'live.json'
            frozen = Path(directory) / 'frozen.json'
            live.write_bytes(encode(sample()))
            original = live.read_bytes()
            with patch.object(migration.source, 'SOURCE_PATH', live):
                result = migration.freeze(frozen)
                self.assertEqual(migration.read_bundle(frozen), sample())
                self.assertEqual(live.read_bytes(), original)
                self.assertFalse(result['arquivo_origem_modificado'])
                self.assertFalse(result['postgresql_acessado'])
                with self.assertRaises(FileExistsError):
                    migration.freeze(frozen)

    def test_changed_snapshot_blocks_copy_before_writing_destination(self):
        changed = sample()
        changed['timestamp'] = '2026-12-01T12:00:00'
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            path = Path(directory) / 'not-created.json'
            with patch.object(migration.source, 'read', side_effect=[encode(sample()), encode(changed)]):
                with self.assertRaises(ValueError):
                    migration.freeze(path)
            self.assertFalse(path.exists())

    def test_rollback_wrapper_rejects_autocommit_and_always_closes_without_commit(self):
        for autocommit, failure in ((False, False), (False, True), (True, False)):
            connection = Mock(autocommit=autocommit)
            repo = migration.rehearsal_repository(DATABASE, connection_factory=lambda **kw: connection)
            try:
                with repo._connection_factory(read_only=False):
                    if failure:
                        raise RuntimeError('PRIVATE')
                    self.assertFalse(autocommit)
            except (RuntimeError, repository.UniFiObservationError):
                self.assertTrue(autocommit or failure)
            connection.rollback.assert_called_once()
            connection.close.assert_called_once()
            connection.commit.assert_not_called()

    def test_production_database_and_wrong_sql_identity_never_authorize_rehearsal(self):
        for database in ('sentinel', 'postgres', DATABASE + '_extra', DATABASE.upper()):
            with self.assertRaises(repository.UniFiObservationError):
                migration.rehearsal_repository(database)
        repo = migration.rehearsal_repository(DATABASE, connection_factory=Mock())
        cursor = Mock()
        for identity in (('sentinel', 'sentinel_collector', 5433),
                         (DATABASE, 'sentinel_admin', 5433), (DATABASE, 'sentinel_collector', 5432)):
            cursor.fetchone.return_value = identity
            with self.assertRaises(repository.UniFiObservationError):
                repo._identity_validator(cursor)

    def test_repository_initialize_is_reverted_with_projection_boundary_isolated(self):
        db = Model()
        db.identity = (DATABASE, 'sentinel_collector', 5433)
        connections = []
        class Connection:
            autocommit = False
            def __init__(self, *, read_only):
                self.value = Cursor(db, read_only)
                self.rolled_back = self.closed = False
                connections.append(self)
            def cursor(self):
                return self.value
            def rollback(self):
                self.rolled_back = True
            def close(self):
                self.closed = True
        repo = migration.rehearsal_repository(DATABASE, connection_factory=Connection)
        repo._projection_writer = Mock()
        payload = sample()
        digest = migration.source.simulate(payload, now=NOW)['digest_carga']
        with patch.object(migration, 'read_bundle', return_value=payload), patch.object(
                migration, 'fingerprint', side_effect=[b'PRIVATE', b'PRIVATE']):
            result = migration.rehearse(repo, Path('not-opened'), digest)
        self.assertTrue(result['rollback_confirmado'])
        self.assertFalse(result['commit_executado'])
        self.assertTrue(result['projecoes_normalizadas_conferidas'])
        self.assertIsNone(db.row)
        self.assertTrue(all(connection.rolled_back and connection.closed for connection in connections))
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_wrong_digest_or_changed_mirrors_cannot_confirm_rehearsal(self):
        repo = Mock()
        payload = sample()
        digest = migration.source.simulate(payload, now=NOW)['digest_carga']
        with patch.object(migration, 'read_bundle', return_value=payload):
            with self.assertRaises(repository.UniFiObservationError):
                migration.rehearse(repo, Path('not-opened'), 'a' * 64)
            repo.read.assert_not_called()
            repo.read.side_effect = [repository.UniFiObservationError('nao_inicializado')] * 2
            repo.initialize.return_value = repository.ObservationSnapshot(1, payload)
            with patch.object(migration, 'fingerprint', side_effect=[b'old', b'changed']):
                with self.assertRaises(repository.UniFiObservationError):
                    migration.rehearse(repo, Path('not-opened'), digest)

    def test_cli_wrong_host_is_sanitized_and_apply_requires_explicit_guards(self):
        with patch.dict('os.environ', COMPUTERNAME='NOT_RIGEL'), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(migration.main(['--freeze-to', 'not-created']), 1)
        self.assertEqual(json.loads(output.getvalue())['etapa'], 'validacao_contexto')
        with patch.dict('os.environ', COMPUTERNAME='RIGEL'), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(migration.main(['--apply']), 1)
        self.assertFalse(json.loads(output.getvalue())['resultado_de_commit_incerto_possivel'])

    def test_apply_refuses_missing_confirmations_changed_source_or_running_web_before_initializing(self):
        payload = sample()
        digest = migration.source.simulate(payload, now=NOW)['digest_carga']
        complete = ['--apply', '--source', 'frozen.json', '--expected-digest', digest,
                    '--writers-stopped', '--runtime-account-confirmed']
        cases = [(complete[:4], False, False), (complete[:-1], False, False),
                 (complete, True, False), (complete, False, True)]
        for arguments, enabled, running in cases:
            repo = Mock()
            with patch.dict('os.environ', COMPUTERNAME='RIGEL', SENTINEL_RUNTIME_MODE='production'), \
                 patch.object(migration, 'read_bundle', return_value=payload), \
                 patch.object(migration, 'verify_live', return_value=True), \
                 patch.object(repository, 'UniFiObservationRepository', return_value=repo), \
                 patch('services.unifi_observation_storage.enabled', return_value=enabled), \
                 patch('scripts.database.migrate_vm_runtime.require_stopped_web',
                       side_effect=RuntimeError('PRIVATE') if running else None), \
                 redirect_stdout(io.StringIO()) as output:
                # The first case has no digest value, so use a well-formed wrong digest.
                if arguments == complete[:4]:
                    arguments = complete[:4] + ['0' * 64]
                self.assertEqual(migration.main(arguments), 1)
            repo.initialize.assert_not_called()
            result = json.loads(output.getvalue())
            self.assertFalse(result['resultado_de_commit_incerto_possivel'])
            self.assertNotIn('PRIVATE', output.getvalue())

    def test_uncertain_commit_is_reported_and_check_database_never_opens_json(self):
        payload = sample()
        digest = migration.source.simulate(payload, now=NOW)['digest_carga']
        repo = Mock()
        repo.initialize.side_effect = RuntimeError('PRIVATE_SQL_ERROR')
        repo.read_validated.return_value = repository.ObservationSnapshot(2, payload)
        with patch.dict('os.environ', COMPUTERNAME='RIGEL', SENTINEL_RUNTIME_MODE='production'), \
             patch.object(migration, 'read_bundle', return_value=payload) as read, \
             patch.object(migration, 'verify_live', return_value=True), \
             patch.object(repository, 'UniFiObservationRepository', return_value=repo), \
             patch('services.unifi_observation_storage.enabled', return_value=False), \
             patch('scripts.database.migrate_vm_runtime.require_stopped_web'):
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(migration.main(['--apply', '--source', 'frozen.json', '--expected-digest', digest,
                    '--writers-stopped', '--runtime-account-confirmed']), 1)
            self.assertTrue(json.loads(output.getvalue())['resultado_de_commit_incerto_possivel'])
            self.assertNotIn('PRIVATE', output.getvalue())
            read.reset_mock()
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(migration.main(['--check-database']), 0)
            read.assert_not_called()
            result = json.loads(output.getvalue())
            self.assertEqual(result['revisao'], 2)
            self.assertFalse(result['cadastro_json_lido'])
            self.assertTrue(result['projecoes_normalizadas_conferidas'])


if __name__ == '__main__':
    unittest.main()
