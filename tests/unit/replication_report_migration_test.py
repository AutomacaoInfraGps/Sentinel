from contextlib import contextmanager, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import migrate_replication_report as migration
from services.replication_report_repository import ReplicationReportError, ReplicationReportRepository
from tests.unit import replication_report_storage_test as fixtures
from tests.unit.replication_report_repository_test import sample


DATABASE = 'sentinel_replication_report_rehearsal_20261215_100000_001'


class ReplicationReportMigrationTest(unittest.TestCase):
    def setUp(self):
        fixtures.ReplicationReportStorageTest.setUp(self)
        self.bundle = self.root / 'bundle.json'
        self.raw = json.dumps(sample()).encode()
        self.bundle.write_bytes(self.raw)
        self.snapshot = migration.build_snapshot(self.raw)

    def cli(self, *args):
        with patch.object(migration.repository, 'ReplicationReportRepository', return_value=self.repo), \
                redirect_stdout(StringIO()) as output:
            result = migration.main(list(args))
        return result, json.loads(output.getvalue())

    def test_default_simulation_no_sql_and_digest_matches_dual_source_audit(self):
        self.local.write_text(json.dumps(sample()['local']))
        self.public.write_text(json.dumps(sample()['publica']))
        code, report = self.cli()
        self.assertEqual(code, 0)
        self.assertEqual(report['digest_carga'], self.snapshot.digest)
        self.assertFalse(report['postgresql_acessado'])
        self.assertEqual(self.db.calls, [])
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_readonly_check_never_opens_source_and_compares_full_bundle_when_explicit(self):
        self.repo.initialize(sample())
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('No JSON')):
            code, report = self.cli('--check-database')
        self.assertEqual(code, 0)
        self.assertFalse(report['cadastro_json_lido'])
        code, report = self.cli('--check-database', '--verify-source', '--source', str(self.bundle))
        self.assertEqual(code, 0)
        self.assertTrue(report['conteudo_integral_confere_com_origem'])
        changed = sample()
        changed['publica']['detalhes']['erros_operacionais'] = []
        self.bundle.write_text(json.dumps(changed))
        self.assertEqual(self.cli('--check-database', '--verify-source', '--source', str(self.bundle))[0], 1)

    def test_bundle_is_required_not_individual_json_and_none_does_not_mean_empty(self):
        for raw in (b'null', b'{}', b'[]', b'{"local":null,"publica":null}',
                    b'{"local":null,"local":{},"publica":null}', b'not JSON'):
            with self.assertRaises(ReplicationReportError):
                migration.build_snapshot(raw)
        with self.assertRaises(ReplicationReportError):
            migration.build_snapshot(json.dumps(sample()['local']).encode())

    def test_source_changed_or_permission_error_does_not_fall_back_to_other_source(self):
        with patch.object(Path, 'read_bytes', side_effect=PermissionError('PRIVATE')):
            code, report = self.cli()
        self.assertEqual(code, 1)
        self.assertNotIn('PRIVATE', json.dumps(report))
        with patch.object(migration.storage, 'source_paths', side_effect=[{'local': self.local, 'publica': self.public}, {}]):
            with self.assertRaises(ReplicationReportError):
                migration.capture_live()

    def test_wrong_runtime_or_rehearsal_database_never_connects(self):
        with patch.dict('os.environ', {'COMPUTERNAME': 'OTHER'}):
            self.assertEqual(self.cli('--check-database')[0], 1)
        for database in ('sentinel', 'postgres', DATABASE + ';bad'):
            with self.assertRaises(ReplicationReportError):
                migration.rehearsal_repository(database)
        self.assertEqual(self.db.calls, [])

    def test_rollback_connection_always_rolls_back_closes_and_rejects_autocommit(self):
        for autocommit, fail in ((False, False), (False, True), (True, False)):
            connection = MagicMock(autocommit=autocommit)
            repo = migration.rehearsal_repository(DATABASE, connection_factory=lambda **kwargs: connection)
            try:
                with repo._connection_factory():
                    if fail:
                        raise RuntimeError('PRIVATE')
            except (RuntimeError, ReplicationReportError):
                pass
            connection.rollback.assert_called_once()
            connection.close.assert_called_once()
            connection.commit.assert_not_called()

    def test_rehearsal_uses_real_repository_with_rollback_and_preserves_legacy_fingerprint(self):
        @contextmanager
        def rollback(*, read_only=False):
            previous = self.db.row
            try:
                with self.db.connection(read_only=read_only) as connection:
                    yield connection
            finally:
                self.db.row = previous
        repo = ReplicationReportRepository(connection_factory=rollback)
        args = ('--source', str(self.bundle), '--rehearse-db', DATABASE, '--expected-digest', self.snapshot.digest)
        with patch.object(migration, 'rehearsal_repository', return_value=repo), \
                patch.object(migration, '_legacy_fingerprint', return_value=b'same'):
            code, report = self.cli(*args)
        self.assertEqual(code, 0)
        self.assertTrue(report['rollback_confirmado'])
        self.assertFalse(report['commit_executado'])
        self.assertTrue(report['espelho_legado_preservado'])
        self.assertIsNone(self.db.row)
        with patch.object(migration, 'rehearsal_repository', return_value=repo), \
                patch.object(migration, '_legacy_fingerprint', side_effect=[b'before', b'changed']):
            self.assertEqual(self.cli(*args)[0], 1)
        self.assertIsNone(self.db.row)

    def test_wrong_digest_preexisting_authority_or_changed_bundle_blocks_rehearsal(self):
        args = ('--source', str(self.bundle), '--rehearse-db', DATABASE, '--expected-digest')
        with patch.object(migration, 'rehearsal_repository') as factory:
            self.assertEqual(self.cli(*args, 'wrong')[0], 1)
            factory.assert_not_called()
        self.repo.initialize(sample())
        with patch.object(migration, 'rehearsal_repository', return_value=self.repo):
            self.assertEqual(self.cli(*args, self.snapshot.digest)[0], 1)
        self.assertEqual(self.repo.read().revision, 1)


if __name__ == '__main__':
    unittest.main()
