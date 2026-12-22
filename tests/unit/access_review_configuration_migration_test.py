from copy import deepcopy
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.database import migrate_access_review_configuration as migration
from services import access_review_configuration_repository as repository
from tests.unit.access_review_configuration_repository_test import sample
from tests.unit.regional_access_repository_test import Model
from tests.unit.regional_access_migration_test import NativeConnection

DB='sentinel_access_review_config_rehearsal_20261222_180000_123'


class ConfigurationMigrationTest(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'configuracoes-revisao-acessos.json'
        self.payload=sample()
        self.path.write_text(json.dumps(self.payload),encoding='utf-8')
        self.digest=repository.public_digest(self.payload)
        self.query=patch('tests.unit.regional_access_repository_test.repository.READ_SQL',repository.READ_SQL)
        self.query.start(); self.addCleanup(self.query.stop)
        self.model=Model(); self.model.identity=(DB,'sentinel_collector',5433)
        self.connections=[]
        def connect(*,read_only):
            db=NativeConnection(self.model,read_only)
            self.connections.append(db)
            return db
        self.repo=migration.rehearsal_repository(DB,connection_factory=connect)

    def test_full_select_before_rollback_and_empty_authority_after(self):
        with patch.object(migration,'fingerprint',return_value=[{'rows':5}]):
            report=migration.rehearse(self.repo,self.path,self.digest)
        self.assertTrue(report['select_integral_antes_rollback_confere'])
        self.assertTrue(report['rollback_confirmado'])
        self.assertTrue(report['autoridade_isolada_vazia_apos_rollback'])
        self.assertFalse(report['commit_dados_executado'])
        self.assertIsNone(self.model.row)
        self.assertEqual(len(self.connections),3)
        self.assertTrue(all(db.rolled_back and db.closed for db in self.connections))
        self.assertEqual(self.repo._rehearsal_rereads[0].payload,self.payload)
        self.assertNotIn('PRIVATE',json.dumps(report))

    def test_wrong_digest_never_opens_sql_or_creates_frozen_file(self):
        with self.assertRaises(repository.ConfigurationStoreError):
            migration.rehearse(self.repo,self.path,'0'*64)
        self.assertEqual(self.connections,[])
        target=self.path.with_name('new.json')
        with patch.object(migration.simulation,'read_sources',return_value=self.payload):
            with self.assertRaises(repository.ConfigurationStoreError):
                migration.freeze(target,'0'*64)
        self.assertFalse(target.exists())

    def test_wrong_database_identity_or_existing_authority_cannot_be_overwritten(self):
        with self.assertRaises(repository.ConfigurationStoreError):
            migration.rehearsal_repository('sentinel')
        for identity in [('sentinel','sentinel_collector',5433),(DB,'sentinel_admin',5433),(DB,'sentinel_collector',5432)]:
            self.model.identity=identity
            with self.assertRaises(repository.ConfigurationStoreError):
                migration.rehearse(self.repo,self.path,self.digest)
        self.assertFalse(any(sql.startswith('INSERT ') for sql in self.model.statements))
        self.model.identity=(DB,'sentinel_collector',5433)
        self.model.row=(1,2,self.payload)
        with self.assertRaises(repository.ConfigurationStoreError):
            migration.rehearse(self.repo,self.path,self.digest)
        self.assertEqual(self.model.row[1],2)

    def test_full_url_change_is_rejected_even_with_identical_public_digest(self):
        changed=deepcopy(self.payload); changed['linux']['zabbix_url']='https://OTHER_PRIVATE_HOST/path'
        self.assertEqual(repository.public_digest(changed),self.digest)
        with patch.object(migration,'read_bundle',side_effect=[self.payload,changed]), \
                patch.object(migration,'fingerprint',return_value=[]):
            with self.assertRaises(repository.ConfigurationStoreError):
                migration.rehearse(self.repo,self.path,self.digest)
        self.assertIsNone(self.model.row)
        self.assertTrue(all(db.closed and db.rolled_back for db in self.connections))

    def test_divergent_returning_or_changed_other_tables_is_not_success(self):
        self.model.corrupt_return=True
        with patch.object(migration,'fingerprint',return_value=[]):
            with self.assertRaises(repository.ConfigurationStoreError):
                migration.rehearse(self.repo,self.path,self.digest)
        self.assertIsNone(self.model.row)
        self.model.corrupt_return=False
        with patch.object(migration,'fingerprint',side_effect=[[],[{'changed':True}]]):
            with self.assertRaises(repository.ConfigurationStoreError):
                migration.rehearse(self.repo,self.path,self.digest)

    def test_autocommit_is_rejected_and_connection_closed(self):
        db=NativeConnection(self.model,False); db.autocommit=True
        repo=migration.rehearsal_repository(DB,connection_factory=lambda **kwargs:db)
        with self.assertRaises(repository.ConfigurationStoreError):
            repo.initialize(self.payload)
        self.assertTrue(db.rolled_back and db.closed)

    def test_freeze_is_exclusive_reloads_full_payload_and_never_changes_source(self):
        destination=self.path.with_name('new.json')
        original=self.path.read_bytes()
        with patch.object(migration.simulation,'read_sources',return_value=self.payload):
            report=migration.freeze(destination,self.digest)
            with self.assertRaises(FileExistsError):
                migration.freeze(destination,self.digest)
        self.assertEqual(migration.read_bundle(destination),self.payload)
        self.assertTrue(report['copia_integral_relegida_confere'])
        self.assertEqual(self.path.read_bytes(),original)
        self.assertNotIn('PRIVATE',json.dumps(report))

    def test_cli_rejects_public_paths_and_sanitizes_failures(self):
        with self.assertRaises(repository.ConfigurationStoreError):
            migration.assert_private_path(self.path)
        from contextlib import redirect_stdout
        with patch('scripts.database.postgresql_backup.runtime_guard',side_effect=RuntimeError('PRIVATE_DETAILS')), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(migration.main(['--freeze-to',str(self.path),'--expected-digest',self.digest]),1)
        self.assertNotIn('PRIVATE',output.getvalue())
        self.assertFalse(json.loads(output.getvalue())['backend_alterado'])


if __name__=='__main__':
    unittest.main()
