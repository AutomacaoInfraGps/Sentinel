import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from services import certificate_report_storage as storage
from services.certificate_report_repository import CertificateReportError, CertificateReportRepository
from tests.unit.certificate_report_repository_test import Model, sample


class CertificateReportStorageTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'report.json'
        self.config = self.root / 'storage.json'
        self.required = self.root / 'required.json'
        for name, value in (('SOURCE_PATH', self.source), ('CONFIG_PATH', self.config), ('REQUIRED_PATH', self.required)):
            self.enterContext(patch.object(storage, name, value))
        self.enterContext(patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}))
        self.db = Model()
        self.repo = CertificateReportRepository(connection_factory=self.db.connection)
        self.repo.initialize(sample())
        self.factory = self.enterContext(patch.object(storage, 'CertificateReportRepository', return_value=self.repo))

    def configure(self):
        self.required.write_text('{"version":1}')
        self.config.write_text('{"backend":"postgresql"}')

    def test_legacy_stays_atomic_json_without_connecting_sql(self):
        token = storage.begin(self.source)
        storage.publish(self.source, sample(), token)
        self.assertEqual(json.loads(self.source.read_text(encoding='utf-8')), sample())
        self.assertEqual(list(self.root.glob('*.tmp')), [])
        self.factory.assert_not_called()

    def test_primary_does_not_need_create_or_read_json(self):
        self.configure()
        token = storage.begin(self.source)
        self.assertEqual(token.revision, 1)
        self.assertNotIn('PRIVATE', repr(token))
        saved = storage.publish(self.source, [], token)
        self.assertEqual(saved.revision, 2)
        self.assertEqual(storage.read(self.source).payload, [])
        self.assertFalse(self.source.exists())

    def test_partial_invalid_duplicate_flags_and_runtime_refuse_without_sql(self):
        for config, required in ((None, '{"version":1}'), ('{"backend":"postgresql"}', None),
                                 ('[]', '{"version":1}'), ('{"backend":"json"}', '{"version":1}'),
                                 ('{"backend":"postgresql"}', '{"version":true}'),
                                 ('{"backend":"postgresql","backend":"postgresql"}', '{"version":1}')):
            self.config.unlink(missing_ok=True)
            self.required.unlink(missing_ok=True)
            if config is not None:
                self.config.write_text(config)
            if required is not None:
                self.required.write_text(required)
            with self.assertRaises(CertificateReportError):
                storage.begin(self.source)
        self.configure()
        with patch.dict('os.environ', {'SENTINEL_RUNTIME_MODE': 'hml'}):
            with self.assertRaises(CertificateReportError):
                storage.begin(self.source)
        self.factory.assert_not_called()

    def test_sql_failure_or_missing_authority_never_uses_existing_json(self):
        self.configure()
        self.source.write_text(json.dumps(sample()))
        before = self.source.read_bytes()
        self.db.row = None
        with self.assertRaises(CertificateReportError):
            storage.begin(self.source)
        with self.assertRaises(CertificateReportError):
            storage.read(self.source)
        self.assertEqual(self.source.read_bytes(), before)

    def test_stale_or_reused_publication_preserves_latest_report_without_retry(self):
        self.configure()
        first, second = storage.begin(self.source), storage.begin(self.source)
        storage.publish(self.source, sample()[:1], first)
        for token in (second, second, first):
            with self.assertRaises(CertificateReportError):
                storage.publish(self.source, [], token)
        self.assertEqual(self.repo.read().payload, sample()[:1])
        self.assertFalse(self.source.exists())

    def test_mode_change_in_either_direction_never_switches_destination(self):
        legacy = storage.begin(self.source)
        self.configure()
        with self.assertRaises(CertificateReportError):
            storage.publish(self.source, [], legacy)
        primary = storage.begin(self.source)
        self.config.unlink()
        self.required.unlink()
        with self.assertRaises(CertificateReportError):
            storage.publish(self.source, [], primary)
        self.assertFalse(self.source.exists())
        self.assertEqual(self.repo.read().revision, 1)

    def test_canonical_path_and_commit_failure_never_write_json(self):
        self.configure()
        with self.assertRaises(CertificateReportError):
            storage.begin(self.root / 'alternative.json')
        token = storage.begin(self.source)
        self.db.fail_commit = True
        with self.assertRaises(CertificateReportError):
            storage.publish(self.source, [], token)
        self.assertEqual(self.db.row, (1, 1, sample()))
        self.assertFalse(self.source.exists())

    def test_failed_atomic_replace_preserves_old_json_and_removes_temp_file(self):
        self.source.write_text('original')
        with patch.object(storage.os, 'replace', side_effect=OSError('PRIVATE')):
            with self.assertRaises(OSError):
                storage.publish(self.source, sample(), storage.begin(self.source))
        self.assertEqual(self.source.read_text(), 'original')
        self.assertEqual(list(self.root.glob('*.tmp')), [])


if __name__ == '__main__':
    unittest.main()
