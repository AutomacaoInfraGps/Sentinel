from contextlib import closing, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.database import migrate_switch_update_jobs as migration
from scripts.database.simulate_switch_update_jobs import PreparedHistory, read_history
from services import switch_update_jobs_repository as repository
from tests.unit.switch_update_jobs_repository_test import Model, sample


class SwitchJobsMigrationTest(unittest.TestCase):
    def prepared(self):
        return PreparedHistory(sample(), ((repository.reference('job-1', 'username'), 'TECH_PRIVATE'),), 'PRIVATE_HASH')

    def vault(self):
        return Mock(verify_usernames=Mock(return_value=True))

    def test_initial_load_preserves_full_payload_and_references(self):
        model, prepared = Model(), self.prepared()
        vault = self.vault()
        with patch.object(migration, 'inspect_schema', return_value='presente'):
            result = migration.apply(model.repo(), prepared, vault, repository.public_digest(prepared.payload),
                                     verify_source=lambda: True)
            checked = migration.check(model.repo(), prepared=prepared, vault=vault)
        self.assertTrue(result['commit_executado'])
        self.assertTrue(checked['conteudo_integral_e_referencias_conferem'])
        self.assertEqual(model.commits, 1)
        self.assertEqual(model.repo().read().payload, sample())
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_resume_with_existing_commit_never_calls_initializer_again(self):
        model, prepared = Model(), self.prepared()
        repo = model.repo()
        repo.initialize(prepared.payload, verify_source=lambda: True, verify_references=lambda refs: True)
        with patch.object(migration, 'inspect_schema', return_value='presente'), \
             patch.object(repo, 'initialize', side_effect=AssertionError('must not replay')):
            self.assertTrue(migration.check(repo, prepared=prepared, vault=self.vault())['autoridade_inicializada'])
            with self.assertRaises(repository.SwitchJobsError):
                migration.apply(repo, prepared, self.vault(), repository.public_digest(prepared.payload), verify_source=lambda: True)
        self.assertEqual(model.commits, 1)

    def test_wrong_digest_source_change_or_missing_reference_blocks_load(self):
        for digest, unchanged, references in ((False, True, True), (True, False, True), (True, True, False)):
            model, prepared = Model(), self.prepared()
            vault = self.vault()
            vault.verify_usernames.return_value = references
            with patch.object(migration, 'inspect_schema', return_value='presente'):
                with self.subTest(digest=digest, unchanged=unchanged, references=references), self.assertRaises(repository.SwitchJobsError):
                    migration.apply(model.repo(), prepared, vault,
                        repository.public_digest(prepared.payload) if digest else '0'*64,
                        verify_source=lambda: unchanged)
            self.assertIsNone(model.marker)
            self.assertEqual(model.commits, 0)

    def test_absent_empty_and_partial_authority_are_distinct(self):
        model = Model()
        with patch.object(migration, 'inspect_schema', return_value='ausente'):
            report = migration.check(model.repo())
        self.assertFalse(report['autoridade_inicializada'])
        self.assertFalse(report['destino_vazio'])
        with patch.object(migration, 'inspect_schema', return_value='presente'):
            self.assertTrue(migration.check(model.repo())['destino_vazio'])
            model.tables['switch_update_jobs'] = sample()['jobs']
            with self.assertRaises(repository.SwitchJobsError):
                migration.check(model.repo())

    def test_current_sql_audit_does_not_open_old_sqlite(self):
        model = Model()
        model.repo().initialize(sample(), verify_source=lambda: True, verify_references=lambda refs: True)
        model.marker = (1, 9, 7)
        with patch.object(migration, 'inspect_schema', return_value='presente'), \
             patch.object(migration.simulation, 'read_history', side_effect=AssertionError('must not open source')):
            report = migration.check(model.repo())
        self.assertEqual(report['revisao'], 9)
        self.assertFalse(report['sqlite_lido'])

    def test_initial_source_comparison_never_claims_newer_sql_matches_old_source(self):
        model = Model()
        model.repo().initialize(sample(), verify_source=lambda: True, verify_references=lambda refs: True)
        model.marker = (1, 2, 7)
        with patch.object(migration, 'inspect_schema', return_value='presente'):
            with self.assertRaises(repository.SwitchJobsError):
                migration.check(model.repo(), prepared=self.prepared(), vault=self.vault())

    def test_freeze_uses_sqlite_backup_and_preserves_source_and_full_counter(self):
        from tests.unit.switch_update_jobs_simulation_test import SwitchUpdateJobsSimulationTest
        fixture = SwitchUpdateJobsSimulationTest(methodName='runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.populate()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'historico.sqlite3'
            original = fixture.path.read_bytes()
            with patch.object(migration, 'frozen_path', side_effect=lambda value: Path(value)):
                frozen = migration.freeze(target, source=fixture.path)
                with self.assertRaises(FileExistsError):
                    migration.freeze(target, source=fixture.path)
            self.assertEqual(read_history(target).payload, sample())
            self.assertEqual(frozen.source_fingerprint, read_history(fixture.path).source_fingerprint)
            self.assertEqual(fixture.path.read_bytes(), original)

    def test_runtime_rejected_before_any_sql_password_or_file_write(self):
        output = StringIO()
        with patch.object(migration.recovery, 'runtime_guard', side_effect=RuntimeError('SECRET_PRIVATE')), \
             patch.object(migration, 'prepare_schema') as ddl, redirect_stdout(output):
            self.assertEqual(migration.main(['--prepare-schema']), 1)
        ddl.assert_not_called()
        self.assertNotIn('SECRET_PRIVATE', output.getvalue())

    def test_frozen_path_refuses_arbitrary_input_before_opening_it(self):
        with patch.object(migration, 'verify_directory') as guard:
            for path in ('C:/arbitrary/history.sqlite3', str(migration.simulation.source.DATABASE)):
                with self.assertRaises(repository.SwitchJobsError):
                    migration.frozen_path(path)
        guard.assert_not_called()

    def test_missing_select_is_not_mistaken_for_an_absent_schema(self):
        cursor = Mock()
        cursor.fetchall.side_effect = [[], [(table, 'r') for table in migration.TABLE_COLUMNS]]
        cursor.fetchone.return_value = (True,)
        with self.assertRaises(repository.SwitchJobsError):
            migration.inspect_schema(cursor)

    def test_schema_absent_and_complete_are_identified_without_writing(self):
        for complete in (False, True):
            cursor = Mock()
            cursor.fetchall.side_effect = [
                [(table, col) for table, cols in migration.TABLE_COLUMNS.items() for col in cols] if complete else [],
                [(table, 'r') for table in migration.TABLE_COLUMNS] if complete else []]
            cursor.fetchone.return_value = (complete,)
            self.assertEqual(migration.inspect_schema(cursor), 'presente' if complete else 'ausente')
            self.assertTrue(all(call.args[0].startswith('SELECT') for call in cursor.execute.call_args_list))

    def test_wal_committed_rows_are_included_in_frozen_backup(self):
        import sqlite3
        from tests.unit.switch_update_jobs_simulation_test import SwitchUpdateJobsSimulationTest
        fixture = SwitchUpdateJobsSimulationTest(methodName='runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.populate()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'historico.sqlite3'
            with closing(sqlite3.connect(fixture.path)) as writer:
                writer.execute('PRAGMA journal_mode=WAL')
                writer.execute("UPDATE scheduled_updates SET message='WAL_PRIVATE_CHANGE'")
                writer.commit()
                self.assertTrue(Path(str(fixture.path) + '-wal').exists())
                with patch.object(migration, 'frozen_path', side_effect=lambda value: Path(value)):
                    snapshot = migration.freeze(target, source=fixture.path)
                self.assertEqual(snapshot.payload['jobs'][0]['message'], 'WAL_PRIVATE_CHANGE')
                self.assertEqual(snapshot.payload['last_attempt_id'], 7)

    def test_running_writers_block_ddl_before_password(self):
        with patch.object(migration.recovery, 'runtime_guard'), \
             patch.object(migration, 'ROOT', Path(r'C:\Automacao')), \
             patch('services.switch_firmware_inventory_storage.enabled', return_value=True), \
             patch.object(migration, 'require_stopped', side_effect=repository.SwitchJobsError('fonte_ativa')), \
             patch.object(migration, 'prepare_schema') as ddl, redirect_stdout(StringIO()) as output:
            self.assertEqual(migration.main(['--prepare-schema']), 1)
        ddl.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())['etapa'], 'escritores_parados')


if __name__ == '__main__':
    unittest.main()
