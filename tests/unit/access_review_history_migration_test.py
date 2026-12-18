from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import migrate_access_review_history as migration
from scripts.database import simulate_access_review_history as simulation
from services import access_review_history_repository as repository
from tests.unit import access_review_history_repository_test as fixtures
from tests.unit import access_review_history_simulation_test as sources


class AccessReviewHistoryMigrationTest(unittest.TestCase):
    def prepared(self):
        return simulation.PreparedHistory(fixtures.sample(), 'PRIVATE fingerprint')

    def test_schema_absence_requires_no_physical_objects_and_no_hidden_columns(self):
        cursor = MagicMock()
        cursor.fetchall.side_effect = [[], []]
        self.assertEqual(migration.inspect_schema(cursor), 'ausente')
        cursor.fetchall.side_effect = [[], [('access_review_jobs', 'r')]]
        with self.assertRaises(repository.AccessReviewHistoryError):
            migration.inspect_schema(cursor)
        columns = [(table, column) for table, names in migration.TABLE_COLUMNS.items() for column in names]
        cursor.fetchall.side_effect = [columns, [(table, 'r') for table in migration.TABLE_COLUMNS]]
        self.assertEqual(migration.inspect_schema(cursor), 'presente')

    def test_check_sql_does_not_read_sources_and_reports_absent_without_treating_it_as_empty(self):
        with patch.object(migration, 'state', return_value=(None, False, 'ausente')), \
             patch.object(simulation, 'read_history') as source:
            report = migration.check(object())
        source.assert_not_called()
        self.assertEqual(report['schema_sql'], 'ausente')
        self.assertFalse(report['destino_vazio'])
        self.assertFalse(report['autoridade_inicializada'])
        self.assertFalse(report['sqlite_lido'])

    def test_check_exact_payload_comparison_uses_all_text_not_only_public_digest(self):
        value = fixtures.sample()
        with patch.object(migration, 'state', return_value=(repository.HistorySnapshot(1, value), False, 'presente')):
            report = migration.check(object(), prepared=self.prepared())
        self.assertTrue(report['conteudo_integral_confere_com_copia_congelada'])
        value['jobs'][0]['payload'] += ' '
        with patch.object(migration, 'state', return_value=(repository.HistorySnapshot(1, value), False, 'presente')):
            with self.assertRaises(repository.AccessReviewHistoryError):
                migration.check(object(), prepared=self.prepared())

    def test_apply_preserves_rows_and_replay_or_nonempty_destination_is_refused(self):
        prepared = self.prepared()
        model = fixtures.Model()
        with patch.object(migration, 'state', return_value=(None, True, 'presente')):
            report = migration.apply(model.repo(), prepared, repository.public_digest(prepared.payload), verify_sources=lambda: True)
        self.assertTrue(report['commit_executado'])
        self.assertEqual(model.repo().read().payload, prepared.payload)
        for snapshot, empty in ((model.repo().read(), False), (None, False)):
            with patch.object(migration, 'state', return_value=(snapshot, empty, 'presente')):
                with self.assertRaises(repository.AccessReviewHistoryError):
                    migration.apply(model.repo(), prepared, repository.public_digest(prepared.payload), verify_sources=lambda: True)
        self.assertEqual(model.commits, 1)

    def test_wrong_digest_and_changed_sources_cannot_commit(self):
        prepared = self.prepared()
        model = fixtures.Model()
        with patch.object(migration, 'state', return_value=(None, True, 'presente')):
            for digest, verifier in (('0'*64, lambda: True), (repository.public_digest(prepared.payload), lambda: False)):
                with self.assertRaises(repository.AccessReviewHistoryError):
                    migration.apply(model.repo(), prepared, digest, verify_sources=verifier)
        self.assertEqual(model.commits, 0)
        self.assertIsNone(model.marker)

    def test_freeze_copies_both_sources_and_refuses_overwrite_without_modifying_originals(self):
        fixture = sources.AccessReviewHistorySimulationTest(methodName='runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.populate()
        destination = fixture.root / 'private-copy'
        destination.mkdir()
        before = {p.name: p.read_bytes() for p in fixture.root.glob('*.sqlite3')}
        with patch.object(migration, 'frozen_root', return_value=destination):
            copied = migration.freeze(destination, source=fixture.root)
            self.assertEqual(copied.payload, fixtures.sample())
            with self.assertRaises(FileExistsError):
                migration.freeze(destination, source=fixture.root)
        self.assertEqual(before, {p.name: p.read_bytes() for p in fixture.root.glob('*.sqlite3')})

    def test_frozen_path_rejects_production_and_arbitrary_destination_before_acl_probe(self):
        with patch.object(migration.subprocess, 'run') as process:
            for path in ('C:\\Automacao', 'E:\\Sentinel\\PostgreSQL\\backups\\other',
                         'E:\\Aegis\\PostgreSQL\\backups\\access-review-cutover-20261218_120000_001'):
                with self.assertRaises(repository.AccessReviewHistoryError):
                    migration.frozen_root(path)
            process.assert_not_called()

    def test_cli_readonly_check_never_stops_web_opens_sources_or_applies_schema(self):
        output = StringIO()
        with patch.object(migration, 'ROOT', Path(r'C:\Automacao')), \
             patch.object(migration.recovery, 'runtime_guard'), \
             patch.object(migration, 'check', return_value={'postgresql_acessado': True}), \
             patch.object(migration, 'require_stopped') as stopped, \
             patch.object(migration, 'prepare_schema') as ddl, \
             patch.object(simulation, 'read_history') as source, redirect_stdout(output):
            result = migration.main(['--check-database'])
        self.assertEqual(result, 0)
        stopped.assert_not_called()
        ddl.assert_not_called()
        source.assert_not_called()

    def test_cli_writes_require_external_pause_confirmation_before_any_database_work(self):
        for arguments in (['--prepare-schema'], ['--apply'], ['--freeze-to', 'unused']):
            output = StringIO()
            with patch.object(migration, 'ROOT', Path(r'C:\Automacao')), \
                 patch.object(migration.recovery, 'runtime_guard'), \
                 patch.object(migration, 'prepare_schema') as ddl, \
                 patch.object(migration, 'freeze') as freeze, \
                 patch.object(migration, 'apply') as apply, redirect_stdout(output):
                self.assertEqual(migration.main(arguments), 1)
            self.assertEqual(json.loads(output.getvalue())['codigo'], 'fonte_ativa')
            ddl.assert_not_called()
            freeze.assert_not_called()
            apply.assert_not_called()

    def test_schema_write_requires_verified_backup_even_with_writers_paused(self):
        output = StringIO()
        with patch.object(migration, 'ROOT', Path(r'C:\Automacao')), \
             patch.object(migration.recovery, 'runtime_guard'), \
             patch.object(migration, 'require_stopped'), patch.object(migration.storage, 'enabled', return_value=False), \
             patch.object(migration, 'prepare_schema') as ddl, redirect_stdout(output):
            result = migration.main(['--prepare-schema', '--external-writers-paused'])
        self.assertEqual(result, 1)
        self.assertEqual(json.loads(output.getvalue())['etapa'], 'integridade_backup')
        ddl.assert_not_called()

    def test_probe_primary_requires_valid_selection_before_reading_sql(self):
        output = StringIO()
        with patch.object(migration, 'ROOT', Path(r'C:\Automacao')), \
             patch.object(migration.recovery, 'runtime_guard'), \
             patch.object(migration.storage, 'enabled', return_value=False), \
             patch.object(migration, 'check') as check, redirect_stdout(output):
            self.assertEqual(migration.main(['--probe-primary']), 1)
        check.assert_not_called()

    def test_probe_primary_never_reads_original_sqlite_sources(self):
        output = StringIO()
        with patch.object(migration, 'ROOT', Path(r'C:\Automacao')), \
             patch.object(migration.recovery, 'runtime_guard'), \
             patch.object(migration.storage, 'enabled', return_value=True), \
             patch.object(migration, 'check', return_value={'autoridade_inicializada': True}), \
             patch.object(simulation, 'read_history') as sources, redirect_stdout(output):
            self.assertEqual(migration.main(['--probe-primary']), 0)
        sources.assert_not_called()
        self.assertFalse(json.loads(output.getvalue())['fallback_sqlite_permitido'])

    def test_resume_integral_check_refuses_source_change_after_previous_commit(self):
        output = StringIO()
        changed = simulation.PreparedHistory(fixtures.sample(), 'changed-private-fingerprint')
        with patch.object(migration, 'ROOT', Path(r'C:\Automacao')), \
             patch.object(migration.recovery, 'runtime_guard'), patch.object(migration, 'require_stopped'), \
             patch.object(migration, 'frozen_root', return_value=Path('unused')), \
             patch.object(simulation, 'read_history', side_effect=[self.prepared(), changed]), \
             patch.object(migration, 'check') as check, redirect_stdout(output):
            result = migration.main(['--check-database', '--verify-source', '--source', 'unused', '--external-writers-paused'])
        self.assertEqual(result, 1)
        check.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())['codigo'], 'conflito')

    def test_backup_integrity_check_does_not_require_or_stop_writers(self):
        output = StringIO()
        with patch.object(migration, 'ROOT', Path(r'C:\Automacao')), \
             patch.object(migration.recovery, 'runtime_guard'), patch.object(migration.recovery, 'assert_backup_directory'), \
             patch.object(migration.recovery, 'load_manifest', return_value=(Path('sentinel-test.dump'), {})), \
             patch.object(migration, 'require_stopped') as stopped, redirect_stdout(output):
            self.assertEqual(migration.main(['--check-backup', 'unused']), 0)
        stopped.assert_not_called()


if __name__ == '__main__':
    unittest.main()
