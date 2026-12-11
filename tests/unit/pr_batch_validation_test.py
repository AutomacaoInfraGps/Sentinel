"""The release validator cannot inherit production notification flags or secrets."""

import importlib.util
import io
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('batch_validator', ROOT / 'tools/manual/validate_pr_batch.py')
validator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validator)
REVISION = 'a' * 40


def source_archive(files):
    data = io.BytesIO()
    with ZipFile(data, 'w') as archive:
        for name, value in files.items():
            archive.writestr(name, value)
    return data.getvalue()


class BatchSourceIsolationTest(unittest.TestCase):
    def snapshot(self, root, destination, archive):
        results = [subprocess.CompletedProcess([], 0, (REVISION + '\n').encode()),
                   subprocess.CompletedProcess([], 0, archive)]
        with patch.object(validator.subprocess, 'run', side_effect=results) as run:
            revision = validator.snapshot_source(root, destination)
        self.assertEqual(run.call_args_list[1].args[0][-1], REVISION)
        return revision

    def test_live_sql_bell_flags_and_credentials_are_not_copied_or_modified(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'live'
            root.mkdir()
            settings = root / 'instance/notification-state-storage.json'
            settings.parent.mkdir()
            settings.write_text('{"backend":"postgresql"}')
            guard = settings.with_name('notification-state-sql-only.json')
            guard.write_text('{"version":1}')
            files = {
                'notification_center.py': 'synthetic code',
                'instance/notification-state-storage.json': '{"backend":"postgresql"}',
                'instance/notification-state-sql-only.json': '{"version":1}',
                'INSTANCE/vm-storage.json': '{"backend":"postgresql"}',
                '.credentials/secrets.json': 'synthetic secret',
                '.CREDENTIALS/other.json': 'synthetic secret',
                'data/vms.json': 'synthetic private inventory',
                'environment.json': 'synthetic private config',
                'output/status.json': 'synthetic private cache',
                'backup.dump': 'synthetic backup',
                'tests/fixtures/scope.json': 'synthetic fixture',
            }
            destination = Path(directory) / 'sandbox'
            self.assertEqual(self.snapshot(root, destination, source_archive(files)), REVISION)
            self.assertEqual((destination / 'notification_center.py').read_text(), 'synthetic code')
            self.assertTrue((destination / 'tests/fixtures/scope.json').exists())
            for path in files:
                if path not in ('notification_center.py', 'tests/fixtures/scope.json'):
                    self.assertFalse((destination / path).exists(), path)
            self.assertEqual(settings.read_text(), '{"backend":"postgresql"}')
            self.assertEqual(guard.read_text(), '{"version":1}')
            self.assertTrue((destination / 'output').is_dir())

    def test_archive_traversal_is_rejected_before_any_extraction(self):
        for path in ('../escape.py', '/absolute.py', 'C:/escape.py', 'folder\\escape.py'):
            with self.subTest(path=path), tempfile.TemporaryDirectory() as directory:
                destination = Path(directory) / 'sandbox'
                info = ZipInfo('placeholder.py')
                info.filename = path
                with self.assertRaises(ValueError):
                    self.snapshot(Path(directory), destination,
                                  source_archive({'safe.py': 'synthetic', info: 'synthetic'}))
                self.assertFalse(destination.exists())

    def test_archive_symlink_is_rejected(self):
        data = io.BytesIO()
        info = ZipInfo('link.py')
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        with ZipFile(data, 'w') as archive:
            archive.writestr(info, '../outside')
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(ValueError):
            self.snapshot(Path(directory), Path(directory) / 'sandbox', data.getvalue())


if __name__ == '__main__':
    unittest.main()
