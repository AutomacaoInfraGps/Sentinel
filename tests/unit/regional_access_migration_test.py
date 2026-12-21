from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import subprocess
import unittest
from unittest.mock import patch

from scripts.database import migrate_regional_access as migration
from services import regional_access_repository as repository
from tests.unit.regional_access_repository_test import Cursor, Model, sample

DBNAME = 'sentinel_regional_access_rehearsal_20261221_120000_123'


class NativeConnection(Cursor):
    autocommit = False

    def __init__(self, model, read_only):
        super().__init__(model, read_only)
        self.rolled_back = self.closed = False

    def rollback(self): self.rolled_back = True
    def close(self): self.closed = True

    def __enter__(self):
        raise AssertionError('Native connection context could commit')

    def cursor(self):
        # Cursor.__enter__ is safe; only the connection context is forbidden.
        outer = self
        class CursorContext:
            def __enter__(self): return outer
            def __exit__(self, *args): return False
        return CursorContext()


class RegionalAccessMigrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/'permissoes-regionais.json'
        self.payload = sample()
        self.digest = repository.public_digest(self.payload)
        self.path.write_text(json.dumps(self.payload), encoding='utf-8')
        self.model = Model()
        self.model.identity = (DBNAME, 'sentinel_collector', 5433)
        self.connections = []

        def connect(*, read_only):
            db = NativeConnection(self.model, read_only)
            self.connections.append(db)
            return db
        self.repo = migration.rehearsal_repository(DBNAME, connection_factory=connect)

    def test_real_wrapper_never_enters_connection_context_or_commits(self):
        with patch.object(migration, 'fingerprint', return_value=[{'rows': 5}]):
            result = migration.rehearse(self.repo, self.path, self.digest)
        self.assertTrue(result['rollback_confirmado'])
        self.assertTrue(result['conteudo_integral_retornado_confere'])
        self.assertTrue(result['autoridade_isolada_vazia_apos_rollback'])
        self.assertFalse(result['commit_dados_executado'])
        self.assertIsNone(self.model.row)
        self.assertEqual(len(self.connections), 3)
        self.assertTrue(all(db.rolled_back and db.closed for db in self.connections))
        self.assertEqual(self.connections[1].row[2], self.payload)
        self.assertNotIn('PRIVATE_', json.dumps(result))

    def test_wrong_digest_does_not_open_sql(self):
        with self.assertRaises(repository.RegionalAccessError):
            migration.rehearse(self.repo, self.path, '0'*64)
        self.assertEqual(self.connections, [])

    def test_wrong_database_role_or_port_fails_before_insert(self):
        for identity in (('sentinel', 'sentinel_collector', 5433),
                         (DBNAME, 'sentinel_admin', 5433), (DBNAME, 'sentinel_collector', 5432)):
            self.model.identity = identity
            with self.assertRaises(repository.RegionalAccessError):
                migration.require_empty(self.repo)
        self.assertFalse(any(sql.startswith('INSERT') for sql in self.model.statements))

    def test_production_or_other_rehearsal_name_rejected(self):
        for name in ('sentinel', 'postgres', DBNAME+'x', DBNAME.replace('regional_access', 'switch_jobs')):
            with self.assertRaises(repository.RegionalAccessError):
                migration.rehearsal_repository(name)

    def test_initialized_destination_rejected_without_write(self):
        self.model.row = (1, 2, self.payload)
        with self.assertRaises(repository.RegionalAccessError):
            migration.rehearse(self.repo, self.path, self.digest)
        self.assertEqual(self.model.row[1], 2)
        self.assertFalse(any(sql.startswith('INSERT') for sql in self.model.statements))

    def test_actor_change_with_identical_public_digest_still_rolls_back(self):
        changed = deepcopy(self.payload)
        changed['audit']['events'][0]['actor'] = 'OTHER_PRIVATE_ACTOR'
        self.assertEqual(repository.public_digest(changed), self.digest)
        with patch.object(migration, 'read_bundle', side_effect=[self.payload, changed]), \
                patch.object(migration, 'fingerprint', return_value=[]):
            with self.assertRaises(repository.RegionalAccessError):
                migration.rehearse(self.repo, self.path, self.digest)
        self.assertIsNone(self.model.row)
        self.assertTrue(all(db.rolled_back and db.closed for db in self.connections))

    def test_divergent_returning_payload_is_not_success(self):
        self.payload['audit']['events'][0]['actor'] = 'NEW_PRIVATE_ACTOR'
        self.path.write_text(json.dumps(self.payload), encoding='utf-8')
        self.model.corrupt_return = True
        with patch.object(migration, 'fingerprint', return_value=[]):
            with self.assertRaises(repository.RegionalAccessError):
                migration.rehearse(self.repo, self.path, self.digest)
        self.assertIsNone(self.model.row)

    def test_changes_to_other_tables_fail_rehearsal(self):
        with patch.object(migration, 'fingerprint', side_effect=[[], [{'changed': True}]]):
            with self.assertRaises(repository.RegionalAccessError):
                migration.rehearse(self.repo, self.path, self.digest)

    def test_autocommit_is_rejected_and_connection_closed(self):
        db = NativeConnection(self.model, False)
        db.autocommit = True
        repo = migration.rehearsal_repository(DBNAME, connection_factory=lambda **kw: db)
        with self.assertRaises(repository.RegionalAccessError):
            repo.initialize(self.payload)
        self.assertTrue(db.closed and db.rolled_back)
        self.assertIsNone(db.row)

    def test_freeze_exclusive_and_full_private_payload_preserved(self):
        destination = self.path.with_name('new.json')
        with patch.object(migration.simulation, 'read_sources', return_value=self.payload):
            result = migration.freeze(destination, self.digest)
            with self.assertRaises(FileExistsError):
                migration.freeze(destination, self.digest)
        self.assertEqual(migration.read_bundle(destination), self.payload)
        self.assertTrue(result['copia_integral_relegida_confere'])
        self.assertNotIn('PRIVATE_', json.dumps(result))

    def test_freeze_wrong_digest_creates_no_copy(self):
        destination = self.path.with_name('new.json')
        with patch.object(migration.simulation, 'read_sources', return_value=self.payload):
            with self.assertRaises(repository.RegionalAccessError):
                migration.freeze(destination, '0'*64)
        self.assertFalse(destination.exists())

    def test_cli_rejects_public_or_noncanonical_directory(self):
        with self.assertRaises(repository.RegionalAccessError):
            migration.assert_private_path(self.path)

    def test_duplicate_json_key_or_bom_rejected(self):
        for text in ('{"base":{},"base":{}}', '\ufeff'+json.dumps(self.payload)):
            self.path.write_text(text, encoding='utf-8')
            with self.assertRaises((ValueError, repository.RegionalAccessError)):
                migration.read_bundle(self.path)

    @unittest.skipUnless(os.name == 'nt', 'Windows ACL required')
    def test_native_acl_accepts_private_folder_and_rejects_public_read(self):
        folder = self.path.parent
        script = r'''
$ErrorActionPreference='Stop'
$path=[Console]::In.ReadToEnd()
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
& icacls.exe $path /reset /Q | Out-Null
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& icacls.exe $path /inheritance:r /grant:r ('*'+$sid+':(OI)(CI)F') /Q
exit $LASTEXITCODE
'''
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                                input=str(folder), text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        migration.assert_private_acl(folder, self.path)
        public = r'''
$ErrorActionPreference='Stop'
$path=[Console]::In.ReadToEnd()
& icacls.exe $path /grant '*S-1-1-0:R' /Q
exit $LASTEXITCODE
'''
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', public],
                                input=str(self.path), text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        with self.assertRaises(repository.RegionalAccessError):
            migration.assert_private_acl(folder, self.path)


if __name__ == '__main__':
    unittest.main()
