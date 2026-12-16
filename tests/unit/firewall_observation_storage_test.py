import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from services import firewall_observation_storage as storage
from services.firewall_observation_repository import FirewallObservationError, FirewallObservationRepository
from tests.unit.firewall_observation_repository_test import Model, sample


class FirewallObservationStorageTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source, self.config, self.required = (self.root / name for name in (
            'cache.json', 'storage.json', 'required.json'))
        for name, path in (('SOURCE_PATH', self.source), ('CONFIG_PATH', self.config), ('REQUIRED_PATH', self.required)):
            self.enterContext(patch.object(storage, name, path))
        self.enterContext(patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}))
        self.db = Model()
        self.enterContext(patch('services.firewall_observation_repository._project_normalized', side_effect=self.db.project))
        self.repo = FirewallObservationRepository(connection_factory=self.db.connection)
        self.repo.initialize(sample())
        self.factory = self.enterContext(patch.object(storage, 'FirewallObservationRepository', return_value=self.repo))

    def configure(self):
        self.required.write_text('{"version":1}')
        self.config.write_text('{"backend":"postgresql"}')

    def test_legacy_does_not_read_or_connect_and_writes_atomic_json(self):
        token = storage.begin(self.source)
        self.assertFalse(token.primary)
        self.assertIsNone(token.previous)
        storage.publish(self.source, sample(), token)
        self.assertEqual(json.loads(self.source.read_text(encoding='utf-8')), sample())
        self.assertEqual(list(self.root.glob('*.tmp')), [])
        self.factory.assert_not_called()

    def test_primary_captures_previous_state_and_revision_in_one_read_without_json(self):
        self.configure()
        self.source.write_text('invalid old JSON')
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('No cache')):
            token = storage.begin(self.source)
            self.assertEqual(token.previous, sample())
            self.assertEqual(token.revision, 1)
            self.assertNotIn('PRIVATE', repr(token))
            token.previous['firewalls_por_regional']['REG_TEST'][0]['licencas'] = []
            self.assertEqual(self.repo.read().payload, sample())
            snapshot = storage.publish(self.source, token.previous, token)
            self.assertEqual(snapshot.revision, 2)
            self.assertEqual(storage.read(self.source).payload, token.previous)
        self.assertEqual(self.source.read_text(), 'invalid old JSON')

    def test_partial_invalid_duplicate_flags_and_wrong_runtime_fail_before_sql(self):
        for config, required in ((None, '{"version":1}'), ('{"backend":"postgresql"}', None),
                ('[]', '{"version":1}'), ('{"backend":"json"}', '{"version":1}'),
                ('{"backend":"postgresql"}', '{"version":true}'),
                ('{"backend":"postgresql"}', '{"version":1,"version":1}'),
                ('{"backend":"postgresql","backend":"postgresql"}', '{"version":1}')):
            self.config.unlink(missing_ok=True)
            self.required.unlink(missing_ok=True)
            if config is not None:
                self.config.write_text(config)
            if required is not None:
                self.required.write_text(required)
            with self.assertRaises(FirewallObservationError):
                storage.begin(self.source)
        self.configure()
        for host, mode in (('OTHER', 'production'), ('RIGEL', 'hml')):
            with patch.dict('os.environ', {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}):
                with self.assertRaises(FirewallObservationError):
                    storage.begin(self.source)
        self.factory.assert_not_called()

    def test_sql_failure_or_missing_authority_never_reads_or_overwrites_json(self):
        self.configure()
        self.source.write_text('original')
        self.db.row = None
        for action in (lambda: storage.begin(self.source), lambda: storage.read(self.source)):
            with self.assertRaises(FirewallObservationError):
                action()
        self.assertEqual(self.source.read_text(), 'original')

    def test_stale_collection_does_not_overwrite_new_pending_sequence(self):
        self.configure()
        first, second = storage.begin(self.source), storage.begin(self.source)
        first.previous['firewalls_por_regional']['REG_TEST'][0]['licencas'][0]['expiracao'] = 1790000000
        storage.publish(self.source, first.previous, first)
        with self.assertRaises(FirewallObservationError) as error:
            storage.publish(self.source, second.previous, second)
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(self.repo.read().payload, first.previous)
        self.assertFalse(self.source.exists())
        for token in (second, first):
            with self.assertRaises(FirewallObservationError):
                storage.publish(self.source, sample(), token)

    def test_mode_changes_never_redirect_a_publication(self):
        legacy = storage.begin(self.source)
        self.configure()
        with self.assertRaises(FirewallObservationError):
            storage.publish(self.source, sample(), legacy)
        primary = storage.begin(self.source)
        self.config.unlink()
        self.required.unlink()
        with self.assertRaises(FirewallObservationError):
            storage.publish(self.source, sample(), primary)
        self.assertFalse(self.source.exists())
        self.assertEqual(self.repo.read().revision, 1)

    def test_wrong_path_or_commit_failure_never_creates_json(self):
        self.configure()
        with self.assertRaises(FirewallObservationError):
            storage.begin(self.root / 'other.json')
        token = storage.begin(self.source)
        with self.assertRaises(FirewallObservationError):
            storage.publish(self.root / 'other.json', sample(), token)
        token = storage.begin(self.source)
        self.db.fail_commit = True
        with self.assertRaises(FirewallObservationError):
            storage.publish(self.source, sample(), token)
        self.assertTrue(token.consumed)
        self.assertEqual(self.db.row, (1, 1, sample()))
        self.assertFalse(self.source.exists())

    def test_failed_legacy_replace_preserves_source_and_removes_temporary_file(self):
        self.source.write_text('original')
        token = storage.begin(self.source)
        with patch.object(storage.os, 'replace', side_effect=OSError('PRIVATE')):
            with self.assertRaises(OSError):
                storage.publish(self.source, sample(), token)
        self.assertEqual(self.source.read_text(), 'original')
        self.assertEqual(list(self.root.glob('*.tmp')), [])

    def test_mode_change_before_legacy_replace_aborts_without_creating_source(self):
        token = storage.begin(self.source)
        with patch.object(storage, 'enabled', side_effect=[False, True]):
            with self.assertRaises(FirewallObservationError):
                storage.publish(self.source, sample(), token)
        self.assertFalse(self.source.exists())
        self.assertEqual(list(self.root.glob('*.tmp')), [])

    def test_malformed_flags_do_not_return_legacy_read(self):
        self.configure()
        self.required.write_text('invalid')
        with self.assertRaises(FirewallObservationError):
            storage.read(self.source)
        self.factory.assert_not_called()


if __name__ == '__main__':
    unittest.main()
