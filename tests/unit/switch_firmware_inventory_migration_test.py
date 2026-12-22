from contextlib import redirect_stdout
from contextlib import closing
import io
import json
from pathlib import Path
import tempfile
import sqlite3
import unittest
from unittest.mock import Mock, patch

from scripts.database import migrate_switch_firmware_inventory as migration
from services import switch_firmware_inventory_repository as repository
from tests.unit.switch_firmware_inventory_repository_test import Model, Cursor, sample

ROOT = Path(__file__).resolve().parents[2]
DATABASE = 'sentinel_switch_firmware_rehearsal_20261217_100000_001'


class FirmwareInventoryMigrationTest(unittest.TestCase):
    def test_pre_stop_guard_reads_only_status_and_blocks_running_updates_without_changes(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            path = Path(directory) / 'jobs.sqlite3'
            with closing(sqlite3.connect(path)) as connection:
                connection.execute('CREATE TABLE scheduled_updates (status TEXT, secret TEXT)')
                connection.execute("INSERT INTO scheduled_updates VALUES ('scheduled','PRIVATE_SECRET')")
                connection.commit()
            before = path.read_bytes()
            migration.require_idle_updates(path)
            self.assertEqual(path.read_bytes(), before)
            with closing(sqlite3.connect(path)) as connection:
                connection.execute("UPDATE scheduled_updates SET status='running'")
                connection.commit()
            before = path.read_bytes()
            with self.assertRaises(repository.FirmwareInventoryError):
                migration.require_idle_updates(path)
            self.assertEqual(path.read_bytes(), before)
    def test_freeze_preserves_native_values_without_jobs_or_overwriting_copy(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            frozen = Path(directory) / 'inventory.json'
            with patch.object(migration.source, 'read_inventory', return_value=(sample(), {'banco_aberto': True})) as read:
                report = migration.freeze(frozen)
                self.assertEqual(read.call_count, 2)
                self.assertEqual(migration.read_bundle(frozen), sample())
                self.assertTrue(report['copia_criada'])
                self.assertFalse(report['tabelas_de_jobs_consultadas'])
                with self.assertRaises(FileExistsError):
                    migration.freeze(frozen)

    def test_changed_source_refuses_copy_without_creating_any_file(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            frozen = Path(directory) / 'inventory.json'
            changed = [dict(sample()[0], current_version='changed')]
            with patch.object(migration.source, 'read_inventory', side_effect=[(sample(), {}), (changed, {})]):
                with self.assertRaises(ValueError):
                    migration.freeze(frozen)
            self.assertFalse(frozen.exists())

    def test_isolated_repository_cannot_connect_to_production_or_other_database_names(self):
        for name in ('sentinel', 'postgres', DATABASE.upper(), DATABASE + '_extra'):
            with self.assertRaises(repository.FirmwareInventoryError):
                migration.rehearsal_repository(name)
        repo = migration.rehearsal_repository(DATABASE)
        for identity in (('sentinel', 'sentinel_collector', 5433),
                         (DATABASE, 'sentinel_admin', 5433), (DATABASE, 'sentinel_collector', 5432)):
            cursor = Mock()
            cursor.fetchone.return_value = identity
            with self.assertRaises(repository.FirmwareInventoryError):
                repo._identity_validator(cursor)

    def test_autocommit_or_exception_always_rolls_back_and_closes_without_commit(self):
        for autocommit, failure in ((False, False), (True, False), (False, True)):
            connection = Mock(autocommit=autocommit)
            repo = migration.rehearsal_repository(DATABASE, connection_factory=lambda **kwargs: connection)
            try:
                with repo._connection_factory():
                    if failure:
                        raise RuntimeError('PRIVATE')
            except (RuntimeError, repository.FirmwareInventoryError):
                self.assertTrue(autocommit or failure)
            connection.rollback.assert_called_once()
            connection.close.assert_called_once()
            connection.commit.assert_not_called()

    def test_real_repository_initialization_is_reverted_and_old_mirrors_fingerprints_are_preserved(self):
        model = Model()
        model.identity = (DATABASE, 'sentinel_collector', 5433)
        connections = []
        class InventoryCursor(Cursor):
            def execute(inner, sql, params=None):
                if sql.startswith('SELECT * FROM operacional.'):
                    model.sql.append(sql)
                    inner.result = [('PRIVATE_EXISTING_ROW',)]
                else:
                    super().execute(sql, params)
            def fetchall(inner):
                return inner.result
        class Connection:
            autocommit = False
            def __init__(inner, *, read_only):
                inner.value = InventoryCursor(model, read_only)
                inner.rolled_back = inner.closed = False
                connections.append(inner)
            def cursor(inner):
                return inner.value
            def rollback(inner):
                inner.rolled_back = True
            def close(inner):
                inner.closed = True
        repo = migration.rehearsal_repository(DATABASE, connection_factory=Connection)
        digest = migration.source.summarize(sample())['digest_carga']
        with patch.object(migration, 'read_bundle', return_value=sample()):
            report = migration.rehearse(repo, Path('not-opened'), digest)
        self.assertTrue(report['rollback_confirmado'])
        self.assertFalse(report['commit_executado'])
        self.assertTrue(report['espelho_anterior_preservado'])
        self.assertFalse(report['espelho_gravado_nesta_etapa'])
        self.assertIsNone(model.row)
        self.assertTrue(all(connection.closed and connection.rolled_back for connection in connections))
        self.assertEqual(sum(connection.value.row is not None for connection in connections), 1)
        self.assertFalse(any(sql.startswith(('INSERT ', 'UPDATE ')) and 'switch_firmware_inventory_runtime' not in sql
                             for sql in model.sql))

    def test_wrong_digest_cannot_start_rehearsal(self):
        repo = Mock()
        with patch.object(migration, 'read_bundle', return_value=sample()):
            with self.assertRaises(repository.FirmwareInventoryError):
                migration.rehearse(repo, Path('not-opened'), '0' * 64)
        repo.initialize.assert_not_called()

    def test_cli_wrong_host_has_sanitized_failure_before_any_operation(self):
        with patch.dict('os.environ', COMPUTERNAME='OTHER'), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(migration.main(['--freeze-to', 'not-created']), 1)
        self.assertEqual(json.loads(output.getvalue())['etapa'], 'validacao_contexto')
        self.assertNotIn('PRIVATE', output.getvalue())

    def test_cli_production_apply_is_explicit_and_readonly_check_does_not_open_sqlite(self):
        model = Model()
        repo = repository.FirmwareInventoryRepository(connection_factory=model.connection)
        payload = sample()
        digest = migration.source.summarize(payload)['digest_carga']
        with patch.dict('os.environ', COMPUTERNAME='RIGEL', SENTINEL_RUNTIME_MODE='production'), \
             patch.object(migration, 'read_bundle', return_value=payload), \
             patch.object(migration, 'verify_live', return_value=True), \
             patch.object(repository, 'FirmwareInventoryRepository', return_value=repo), \
             patch('services.switch_firmware_inventory_storage.enabled', return_value=False), \
             patch('scripts.database.migrate_vm_runtime.require_stopped_web'):
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(migration.main(['--apply', '--source', 'frozen.json',
                    '--expected-digest', digest, '--writers-stopped', '--runtime-account-confirmed']), 0)
            self.assertTrue(json.loads(output.getvalue())['commit_executado'])
            with patch.object(migration.source, 'read_inventory', side_effect=AssertionError('No SQLite')), \
                 redirect_stdout(io.StringIO()) as output:
                self.assertEqual(migration.main(['--check-database']), 0)
            self.assertFalse(json.loads(output.getvalue())['sqlite_lido'])
            self.assertNotIn('PRIVATE', output.getvalue())

    def test_missing_confirmation_or_running_web_prevents_initialization(self):
        payload = sample()
        digest = migration.source.summarize(payload)['digest_carga']
        repo = Mock()
        with patch.dict('os.environ', COMPUTERNAME='RIGEL'), \
             patch.object(migration, 'read_bundle', return_value=payload), \
             patch.object(repository, 'FirmwareInventoryRepository', return_value=repo), \
             patch('services.switch_firmware_inventory_storage.enabled', return_value=False), \
             patch('scripts.database.migrate_vm_runtime.require_stopped_web', side_effect=RuntimeError('PRIVATE')):
            for guards in ([], ['--writers-stopped', '--runtime-account-confirmed']):
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(migration.main(['--apply', '--source', 'frozen.json',
                        '--expected-digest', digest] + guards), 1)
                self.assertFalse(json.loads(output.getvalue())['resultado_de_commit_incerto_possivel'])
                self.assertNotIn('PRIVATE', output.getvalue())
        repo.initialize.assert_not_called()


if __name__ == '__main__':
    unittest.main()
