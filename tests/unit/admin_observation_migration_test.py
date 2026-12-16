from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from unittest.mock import MagicMock

from scripts.database import migrate_admin_observation as migration
from services.admin_observation_repository import AdminObservationError, AdminObservationRepository
from tests.unit.admin_observation_repository_test import Model, Cursor, sample

DB = 'sentinel_admin_observation_rehearsal_20261215_100000_001'


class AdminObservationMigrationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name) / 'report.json'
        self.source.write_text(json.dumps(sample()), encoding='utf-8')
        self.db = Model()
        self.db.legacy = {'archive': 'unchanged'}
        self.repo = AdminObservationRepository(connection_factory=self.db.connection)
        self.factory = self.enterContext(patch.object(migration.repository, 'AdminObservationRepository', return_value=self.repo))
        self.enterContext(patch.object(migration.storage, 'enabled', return_value=False))
        self.enterContext(patch.object(migration.storage, 'SOURCE_PATH', self.source))
        self.canonical = self.enterContext(patch.object(migration.storage, '_canonical', return_value=self.source))
        self.enterContext(patch.object(migration, 'allowed_runtime', return_value=True))
        self.stop = self.enterContext(patch('scripts.database.migrate_vm_runtime.require_stopped_web'))

    def run_cli(self, *args):
        output = StringIO()
        with redirect_stdout(output):
            status = migration.main(list(args))
        return status, json.loads(output.getvalue())

    def apply_args(self):
        return ['--apply', '--expected-digest', migration.build_snapshot(self.source.read_bytes()).digest,
                '--writers-stopped', '--runtime-account-confirmed']

    def test_simulation_matches_previous_audit_without_sql_or_web_action(self):
        status, report = self.run_cli()
        self.assertEqual(status, 0)
        self.assertEqual(report, migration.simulate(self.source.read_bytes()))
        self.assertFalse(report['postgresql_acessado'])
        self.assertNotIn('PRIVATE', json.dumps(report))
        self.factory.assert_not_called()
        self.stop.assert_not_called()

    def test_missing_invalid_duplicate_and_empty_source_never_connect(self):
        for raw in (b'bad', b'[]', b'{"dispositivos":{},"dispositivos":{}}', b'{"device":["x","x"]}', b'{"dispositivos":{}}'):
            self.source.write_bytes(raw)
            self.assertEqual(self.run_cli()[0], 1)
        self.assertEqual(self.run_cli('--allow-empty')[0], 0)
        self.source.unlink()
        self.assertEqual(self.run_cli('--allow-empty')[0], 1)
        self.factory.assert_not_called()

    def test_bad_confirmation_context_digest_or_backend_blocks_before_connect(self):
        for args in (['--apply'], self.apply_args()[:-1],
                     ['--apply', '--expected-digest', 'bad', '--writers-stopped', '--runtime-account-confirmed'],
                     ['--verify-source'], ['--rehearse-db', 'sentinel']):
            self.assertEqual(self.run_cli(*args)[0], 1)
        with patch.object(migration, 'allowed_runtime', return_value=False):
            self.assertEqual(self.run_cli(*self.apply_args())[0], 1)
        with patch.object(migration.storage, 'enabled', return_value=True):
            self.assertEqual(self.run_cli(*self.apply_args())[0], 1)
        self.factory.assert_not_called()

    def test_apply_is_unique_transactional_and_never_activates_or_edits_source(self):
        original = self.source.read_bytes()
        status, report = self.run_cli(*self.apply_args())
        self.assertEqual(status, 0)
        self.assertTrue(report['commit_executado'])
        self.assertFalse(report['espelho_legado_alterado_pelo_script'])
        self.assertFalse(report['backend_alterado'])
        self.assertNotIn('cofre_acessado', report)
        self.assertEqual(self.repo.read().payload, sample())
        self.assertEqual(self.source.read_bytes(), original)
        before = deepcopy((self.db.row, self.db.legacy))
        self.assertEqual(self.run_cli(*self.apply_args())[0], 1)
        self.assertEqual((self.db.row, self.db.legacy), before)

    def test_readonly_check_ignores_missing_json_and_compares_full_payload_when_requested(self):
        self.source.unlink()
        status, report = self.run_cli('--check-database')
        self.assertEqual(status, 0)
        self.assertFalse(report['autoridade_inicializada'])
        self.repo.initialize(sample())
        status, report = self.run_cli('--check-database')
        self.assertEqual(status, 0)
        self.assertFalse(report['cadastro_json_lido'])
        self.assertTrue(report['relatorio_sql_validado'])
        self.source.write_text(json.dumps(sample()))
        self.assertEqual(self.run_cli('--check-database', '--verify-source')[0], 0)
        self.source.write_text('{"subject": "other"}')
        self.assertEqual(self.run_cli('--check-database', '--verify-source')[0], 1)
        self.assertEqual(self.repo.read().revision, 1)

    def test_web_or_canonical_path_failure_precedes_sql(self):
        self.stop.side_effect = RuntimeError('PRIVATE_PROCESS_DETAIL')
        status, report = self.run_cli(*self.apply_args())
        self.assertEqual(status, 1)
        self.assertEqual(report['etapa'], 'verificacao_web_parada')
        self.assertFalse(report['resultado_de_commit_incerto_possivel'])
        self.assertNotIn('PRIVATE', json.dumps(report))
        self.stop.side_effect = None
        self.canonical.side_effect = AdminObservationError('conflito')
        self.assertEqual(self.run_cli(*self.apply_args())[0], 1)
        self.factory.assert_not_called()

    def test_changed_file_inside_transaction_rolls_back_authority_without_touching_archive(self):
        initialize = self.repo.initialize
        original = deepcopy(self.db.legacy)
        def changed(payload, *, verify_source):
            def verify():
                self.source.write_text('{}')
                verify_source()
            return initialize(payload, verify_source=verify)
        with patch.object(self.repo, 'initialize', side_effect=changed):
            status, report = self.run_cli(*self.apply_args())
        self.assertEqual(status, 1)
        self.assertEqual(report['codigo'], 'conflito')
        self.assertIsNone(self.db.row)
        self.assertEqual(self.db.legacy, original)

    def test_corrupt_return_or_commit_failure_is_sanitized_and_does_not_claim_success(self):
        original = deepcopy(self.db.legacy)
        for flag in ('corrupt_return', 'fail_commit'):
            setattr(self.db, flag, True)
            status, report = self.run_cli(*self.apply_args())
            self.assertEqual(status, 1)
            self.assertTrue(report['resultado_de_commit_incerto_possivel'])
            self.assertNotIn('PRIVATE', json.dumps(report))
            self.assertNotIn('commit_executado', report)
            self.assertIsNone(self.db.row)
            self.assertEqual(self.db.legacy, original)
            setattr(self.db, flag, False)

    def test_rehearsal_always_rolls_back_and_rejects_wrong_identity_or_autocommit(self):
        # Use the real repository constructor, not the CLI factory patched in setUp.
        constructors = AdminObservationRepository
        connections = []
        def connect(*, read_only=False):
            cursor = Cursor(self.db, read_only)
            cursor.autocommit = False
            cursor.rollback_count = cursor.close_count = 0
            def rollback():
                cursor.rollback_count += 1
            def close():
                cursor.close_count += 1
            cursor.rollback, cursor.close = rollback, close
            connections.append(cursor)
            return cursor
        self.db.identity = (DB, 'sentinel_collector', 5433)
        with patch.object(migration.repository, 'AdminObservationRepository', constructors):
            isolated = migration.rehearsal_repository(DB, connection_factory=connect)
            isolated.initialize(sample())
            self.assertIsNone(self.db.row)
            with self.assertRaises(AdminObservationError):
                isolated.read()
            self.db.identity = ('sentinel', 'sentinel_collector', 5433)
            with self.assertRaises(AdminObservationError):
                isolated.initialize(sample())
            def autocommit_connection(**kwargs):
                cursor = connect(**kwargs)
                cursor.autocommit = True
                return cursor
            invalid = migration.rehearsal_repository(DB, connection_factory=autocommit_connection)
            with self.assertRaises(AdminObservationError):
                invalid.initialize(sample())
        self.assertTrue(all(c.rollback_count == 1 and c.close_count == 1 for c in connections))
        with self.assertRaises(AdminObservationError):
            migration.rehearsal_repository('sentinel', connection_factory=connect)

    def test_rehearsal_success_reports_rollback_without_web_or_source_changes(self):
        from services.admin_observation_repository import ObservationSnapshot
        original = self.source.read_bytes()
        digest = migration.build_snapshot(original).digest
        with patch.object(migration, 'rehearsal_repository', return_value=self.repo), \
                patch.object(migration, 'inspect_database', return_value={'autoridade_inicializada': False}), \
                patch.object(self.repo, 'initialize', return_value=ObservationSnapshot(1, sample())), \
                patch.object(migration, '_legacy_fingerprint', return_value=b'unchanged'):
            status, report = self.run_cli('--rehearse-db', DB, '--expected-digest', digest)
        self.assertEqual(status, 0)
        self.assertTrue(report['rollback_confirmado'])
        self.assertFalse(report['commit_executado'])
        self.assertTrue(report['baseline_acessada'])
        self.assertFalse(report['baseline_modificada'])
        self.assertEqual(self.source.read_bytes(), original)
        self.assertIsNone(self.db.row)
        self.stop.assert_not_called()

    def test_rehearsal_checks_entire_legacy_mirror_after_rollback(self):
        from services.admin_observation_repository import ObservationSnapshot
        digest = migration.build_snapshot(self.source.read_bytes()).digest
        with patch.object(migration, 'rehearsal_repository', return_value=self.repo), \
                patch.object(migration, 'inspect_database', return_value={'autoridade_inicializada': False}), \
                patch.object(self.repo, 'initialize', return_value=ObservationSnapshot(1, sample())), \
                patch.object(migration, '_legacy_fingerprint', side_effect=[b'before', b'after']):
            status, report = self.run_cli('--rehearse-db', DB, '--expected-digest', digest)
        self.assertEqual(status, 1)
        self.assertEqual(report['etapa'], 'conferencia_rollback')
        self.assertFalse(report['resultado_de_commit_incerto_possivel'])
        self.stop.assert_not_called()

    def test_fingerprint_reads_legacy_and_approved_baseline_without_exporting_payload(self):
        from contextlib import contextmanager
        from scripts.database.import_admin_catalog import TABLES
        cursor = MagicMock()
        cursor.fetchall.return_value = [('PRIVATE_ACCOUNT', {'admins': ['PRIVATE_SECRET']})]
        @contextmanager
        def read_cursor():
            yield cursor
        self.repo._cursor = read_cursor
        result = migration._legacy_fingerprint(self.repo)
        self.assertIsInstance(result, bytes)
        self.assertEqual(len(result), 32)
        self.assertEqual([call.args[0] for call in cursor.execute.call_args_list], [
            'SELECT * FROM operacional.' + table for table in (
                *TABLES, 'sincronizacoes_monitor_admins', 'admin_baseline_runtime')])
        self.assertNotIn(b'PRIVATE', result)


if __name__ == '__main__':
    unittest.main()
