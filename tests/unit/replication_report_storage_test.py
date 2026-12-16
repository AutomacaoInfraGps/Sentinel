from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from services import replication_report_storage as storage
from services.replication_report_repository import ReplicationReportError, ReplicationReportRepository
from tests.unit.replication_report_repository_test import Model, sample


class ReplicationReportStorageTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.local, self.public = self.root / 'local.json', self.root / 'public.json'
        self.config, self.required = self.root / 'config.json', self.root / 'guard.json'
        self.db = Model()
        self.repo = ReplicationReportRepository(connection_factory=self.db.connection)
        for context in (
                patch.object(storage, 'SOURCE_PATH', self.local),
                patch.object(storage, 'CONFIG_PATH', self.config),
                patch.object(storage, 'REQUIRED_PATH', self.required),
                patch('scripts.database.audit_replication_sources.public_source_path',
                      return_value=(self.public, 'synthetic')),
                patch.object(storage, 'ReplicationReportRepository', return_value=self.repo),
                patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'})):
            context.start()
            self.addCleanup(context.stop)

    def configure(self):
        self.required.write_text('{"version":1}')
        self.config.write_text('{"backend":"postgresql"}')

    def initialize(self):
        self.repo.initialize(sample())
        self.configure()

    def test_default_is_legacy_without_sql_or_source_reads(self):
        with patch.object(storage, 'ReplicationReportRepository') as repo:
            token = storage.begin()
            self.assertFalse(token.primary)
            repo.assert_not_called()
        self.assertFalse(self.local.exists())
        self.assertFalse(self.public.exists())

    def test_exact_two_flags_and_production_context_are_required(self):
        for guard, config in ((None, '{"backend":"postgresql"}'), ('{"version":1}', None),
                ('{"version":true}', '{"backend":"postgresql"}'),
                ('{"version":1}', '{"backend":"postgresql","extra":1}'),
                ('{"version":1}', '{"backend":"postgresql","backend":"postgresql"}')):
            self.required.unlink(missing_ok=True)
            self.config.unlink(missing_ok=True)
            if guard is not None:
                self.required.write_text(guard)
            if config is not None:
                self.config.write_text(config)
            with self.assertRaises(ReplicationReportError):
                storage.enabled()
            self.assertFalse(storage.legacy_allowed())
        self.configure()
        for host, mode in (('OTHER', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}):
                with self.assertRaises(ReplicationReportError):
                    storage.begin()

    def test_primary_read_does_not_touch_operational_json_or_mutate_authority(self):
        self.initialize()
        original = deepcopy(self.db.row)
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('No operational JSON')):
            self.assertEqual(storage.selected_payload(), sample()['local'])
        self.assertEqual(self.db.row, original)
        self.assertFalse(self.local.exists())
        self.assertFalse(self.public.exists())

    def test_single_source_update_preserves_other_source_and_original_token_privacy(self):
        self.initialize()
        token = storage.begin()
        updated = deepcopy(sample()['publica'])
        updated['replicacao_erro'] = 1
        storage.publish({'publica': updated}, token)
        self.assertEqual(self.repo.read().payload, {'local': sample()['local'], 'publica': updated})
        self.assertNotIn('PRIVATE', repr(token))
        with self.assertRaises(ReplicationReportError):
            storage.publish({'local': sample()['local']}, token)

    def test_web_dual_publication_is_one_sql_commit_with_no_files(self):
        self.initialize()
        token = storage.begin()
        self.db.calls.clear()
        value = sample()['local']
        result = storage.publish({'local': value, 'publica': value}, token)
        self.assertEqual(result.revision, 2)
        self.assertEqual(self.db.calls, [False])
        self.assertEqual(result.payload, {'local': value, 'publica': value})
        self.assertFalse(self.local.exists())
        self.assertFalse(self.public.exists())

    def test_parallel_collections_conflict_without_retry(self):
        self.initialize()
        first, second = storage.begin(), storage.begin()
        storage.publish({'local': sample()['local']}, first)
        with self.assertRaises(ReplicationReportError) as error:
            storage.publish({'publica': sample()['publica']}, second)
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(self.repo.read().revision, 2)

    def test_commit_failure_never_writes_json_and_token_cannot_be_reused(self):
        self.initialize()
        token = storage.begin()
        self.db.fail_commit = True
        with self.assertRaises(ReplicationReportError):
            storage.publish({'local': sample()['local']}, token)
        self.db.fail_commit = False
        self.assertEqual(self.repo.read().revision, 1)
        with self.assertRaises(ReplicationReportError):
            storage.publish({'local': sample()['local']}, token)
        self.assertFalse(self.local.exists())

    def test_mode_or_public_path_change_blocks_before_publication(self):
        token = storage.begin()
        self.initialize()
        with self.assertRaises(ReplicationReportError):
            storage.publish({'local': sample()['local']}, token)
        token = storage.begin()
        with patch('scripts.database.audit_replication_sources.public_source_path',
                   return_value=(self.root / 'different.json', 'synthetic')):
            with self.assertRaises(ReplicationReportError):
                storage.publish({'local': sample()['local']}, token)
        self.assertEqual(self.repo.read().revision, 1)

    def test_primary_unknown_or_null_updates_are_rejected_without_files(self):
        self.initialize()
        for updates in ({}, {'other': {}}, {'local': None}, {'local': {'password': 'PRIVATE'}}):
            with self.assertRaises(ReplicationReportError):
                storage.publish(updates, storage.begin())
        self.assertEqual(self.repo.read().revision, 1)

    def test_missing_authority_does_not_load_existing_json(self):
        self.configure()
        self.local.write_text(json.dumps(sample()['local']))
        with self.assertRaises(ReplicationReportError):
            storage.selected_payload()
        with self.assertRaises(ReplicationReportError):
            storage.begin()

    def test_legacy_atomic_publication_and_failed_replace_cleanup(self):
        payload = sample()['local']
        storage.publish({'local': payload, 'publica': payload}, storage.begin())
        self.assertEqual(json.loads(self.local.read_text()), payload)
        self.assertEqual(json.loads(self.public.read_text()), payload)
        previous = self.local.read_bytes()
        with patch.object(storage.os, 'replace', side_effect=OSError('PRIVATE')):
            with self.assertRaises(OSError):
                storage.publish({'local': payload}, storage.begin())
        self.assertEqual(self.local.read_bytes(), previous)
        self.assertEqual(set(self.root.iterdir()), {self.local, self.public})

    def test_public_summary_is_aggregated_and_does_not_hide_operational_errors(self):
        self.initialize()
        value = storage.public_summary()
        self.assertEqual(value['status'], 'erro')
        self.assertEqual(value['erros'], 2)
        self.assertEqual(value['controladores'], 2)
        self.assertNotIn('PRIVATE', json.dumps(value))
        updated = sample()
        updated['local'] = None
        self.repo.save(updated, expected_revision=1)
        self.assertEqual(storage.public_summary()['erros'], 1)

    def test_uninitialized_counts_are_not_published_as_zero(self):
        self.initialize()
        self.repo.save({'local': {'servidores': []}, 'publica': None}, expected_revision=1)
        with self.assertRaises(ReplicationReportError):
            storage.public_summary()


if __name__ == '__main__':
    unittest.main()
