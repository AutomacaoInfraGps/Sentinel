from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.database import migrate_switch_metadata as migration
from services.switch_metadata_repository import SwitchMetadataRepository, SwitchMetadataError
from tests.unit.switch_metadata_repository_test import Cursor, Model, sample


class SwitchMetadataMigrationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name) / 'metadata.json'
        self.source.write_text(json.dumps(sample()), encoding='utf-8')
        self.db = Model()
        self.repo = SwitchMetadataRepository(connection_factory=self.db.connection)
        self.enterContext(patch.object(migration.storage, 'enabled', return_value=False))
        self.enterContext(patch.object(migration.storage, 'SOURCE_PATH', self.source))
        self.factory = self.enterContext(patch.object(migration.repository, 'SwitchMetadataRepository',
                                                     return_value=self.repo))
        self.enterContext(patch.object(migration, 'allowed_runtime', return_value=True))
        self.stop = self.enterContext(patch('scripts.database.migrate_vm_runtime.require_stopped_web'))

    def run_cli(self, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            status = migration.main(['--source', str(self.source), *args])
        return status, json.loads(output.getvalue())

    def apply_args(self):
        digest = migration.build_snapshot(self.source.read_bytes()).digest
        return ['--apply', '--expected-digest', digest, '--writers-stopped', '--runtime-account-confirmed']

    def test_default_simulation_never_opens_sql_or_stops_web(self):
        code, result = self.run_cli()
        self.assertEqual(code, 0)
        self.assertFalse(result['postgresql_acessado'])
        self.assertEqual(result['registros_metadados'], 3)
        self.assertNotIn('PRIVATE_HOST', json.dumps(result))
        self.factory.assert_not_called()
        self.stop.assert_not_called()
        self.assertIsNone(self.db.row)

    def test_empty_source_requires_explicit_allow_empty(self):
        self.source.write_text('{}')
        self.assertEqual(self.run_cli()[0], 1)
        code, result = self.run_cli('--allow-empty')
        self.assertEqual(code, 0)
        self.assertEqual(result['registros_metadados'], 0)
        self.source.unlink()
        self.assertEqual(self.run_cli('--allow-empty')[0], 1)

    def test_invalid_duplicate_and_secret_fields_are_rejected_without_sql(self):
        for raw in (b'{"host:x":{},"host:x":{}}', b'{"x":{"nested":{"k":1,"k":2}}}',
                    b'{"x":{"senha":"PRIVATE"}}', b'{"x":{"is_core":1}}', b'[]', b'bad'):
            self.source.write_bytes(raw)
            with self.subTest(raw=raw):
                code, result = self.run_cli()
                self.assertEqual(code, 1)
                self.assertNotIn('PRIVATE', json.dumps(result))
        self.factory.assert_not_called()

    def test_canonical_digest_preserves_records_but_ignores_object_key_order(self):
        raw = self.source.read_bytes()
        snapshot = migration.build_snapshot(raw)
        reordered = json.dumps(sample(), sort_keys=True, indent=4).encode()
        other = migration.build_snapshot(reordered)
        self.assertEqual(snapshot.digest, other.digest)
        self.assertNotEqual(snapshot.source_hash, other.source_hash)
        self.assertEqual(snapshot.payload, sample())

    def test_missing_confirmations_or_wrong_digest_never_open_sql(self):
        for args in (['--apply'], self.apply_args()[:-1],
                     ['--apply', '--expected-digest', 'bad', '--writers-stopped', '--runtime-account-confirmed']):
            self.assertEqual(self.run_cli(*args)[0], 1)
        self.factory.assert_not_called()
        self.assertIsNone(self.db.row)

    def test_nonproduction_or_active_backend_refuses_write_without_sql(self):
        with patch.object(migration, 'allowed_runtime', return_value=False):
            self.assertEqual(self.run_cli(*self.apply_args())[0], 1)
        with patch.object(migration.storage, 'enabled', return_value=True):
            self.assertEqual(self.run_cli(*self.apply_args())[0], 1)
        self.factory.assert_not_called()

    def test_web_stop_failure_is_sanitized_and_never_opens_sql(self):
        self.stop.side_effect = RuntimeError('PRIVATE_PROCESS_DETAIL')
        code, result = self.run_cli(*self.apply_args())
        self.assertEqual(code, 1)
        self.assertEqual(result['etapa'], 'verificacao_web_parada')
        self.assertFalse(result['resultado_de_commit_incerto_possivel'])
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.factory.assert_not_called()

    def test_apply_is_unique_and_does_not_activate_backend_or_modify_source(self):
        original = self.source.read_bytes()
        code, result = self.run_cli(*self.apply_args())
        self.assertEqual(code, 0)
        self.assertEqual(result['modo'], 'carga_sql_confirmada')
        self.assertEqual(self.repo.read().payload, sample())
        self.assertEqual(self.source.read_bytes(), original)
        self.assertFalse(result['configuracao_alterada'])
        self.assertEqual(self.run_cli(*self.apply_args())[0], 1)
        self.assertEqual(self.repo.read().revision, 1)

    def test_source_change_inside_transaction_rolls_back(self):
        initialize = self.repo.initialize
        def changed(payload, *, verify_source):
            def verify():
                self.source.write_text('{}')
                return verify_source()
            return initialize(payload, verify_source=verify)
        with patch.object(self.repo, 'initialize', side_effect=changed):
            code, result = self.run_cli(*self.apply_args())
        self.assertEqual(code, 1)
        self.assertEqual(result['codigo'], 'conflito')
        self.assertIsNone(self.db.row)

    def test_sql_check_does_not_read_source_or_claim_missing_authority_is_initialized(self):
        self.source.unlink()
        code, result = self.run_cli('--check-database')
        self.assertEqual(code, 0)
        self.assertFalse(result['autoridade_inicializada'])
        self.repo.initialize(sample())
        code, result = self.run_cli('--check-database')
        self.assertEqual(code, 0)
        self.assertTrue(result['autoridade_inicializada'])
        self.assertFalse(result['cadastro_json_lido'])
        self.assertIsNone(result['conteudo_integral_confere_com_origem'])

    def test_full_comparison_rejects_divergence_without_modifying_sql(self):
        self.repo.initialize(sample())
        self.assertEqual(self.run_cli('--check-database', '--verify-source')[0], 0)
        self.source.write_text('{"other":{}}')
        self.assertEqual(self.run_cli('--check-database', '--verify-source')[0], 1)
        self.assertEqual(self.repo.read().payload, sample())

    def test_failed_commit_never_reports_success_or_exposes_driver_message(self):
        self.db.commit_failure = True
        code, result = self.run_cli(*self.apply_args())
        self.assertEqual(code, 1)
        self.assertTrue(result['resultado_de_commit_incerto_possivel'])
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertIsNone(self.db.row)

    def test_rehearsal_refuses_production_or_unrecognized_database_names(self):
        for name in ('sentinel', 'other', 'sentinel_switch_metadata_rehearsal_bad'):
            with self.assertRaises(SwitchMetadataError):
                migration.rehearsal_repository(name)

    def test_rehearsal_connection_always_rolls_back_and_closes_without_commit(self):
        database = 'sentinel_switch_metadata_rehearsal_20261214_120000_123'
        db = Model()
        db.identity = (database, 'sentinel_collector', 5433)
        connections = []
        class Connection:
            autocommit = False
            def __init__(self):
                self.rollback = Mock()
                self.close = Mock()
                self.commit = Mock(side_effect=AssertionError('Never commit'))
            def cursor(self):
                return Cursor(db, False)
        def connect(**kwargs):
            connection = Connection()
            connections.append(connection)
            return connection
        # Exercise the real rehearsal factory rather than its patched default constructor.
        with patch.object(migration.repository, 'SwitchMetadataRepository', SwitchMetadataRepository):
            repo = migration.rehearsal_repository(database, connection_factory=connect)
        result = repo.initialize(sample())
        self.assertEqual(result.payload, sample())
        self.assertFalse(migration.inspect_database(repo)['autoridade_inicializada'])
        for connection in connections:
            connection.rollback.assert_called_once()
            connection.close.assert_called_once()
            connection.commit.assert_not_called()
        self.assertIsNone(db.row)


if __name__ == '__main__':
    unittest.main()
