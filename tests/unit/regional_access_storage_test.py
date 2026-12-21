import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from services import regional_access_storage as storage
from services.regional_access_repository import RegionalAccessError


class RegionalAccessSelectionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = self.root/'regional-access-storage.json'
        self.required = self.root/'regional-access-sql-only.json'
        for target, value in (('CONFIG_PATH', self.config), ('REQUIRED_PATH', self.required)):
            context = patch.object(storage, target, value)
            context.start(); self.addCleanup(context.stop)
        context = patch.dict(os.environ, COMPUTERNAME='RIGEL', SENTINEL_RUNTIME_MODE='production')
        context.start(); self.addCleanup(context.stop)

    def select(self):
        self.config.write_text('{"backend":"postgresql"}', encoding='utf-8')
        self.required.write_text('{"version":1}', encoding='utf-8')

    def test_absent_selection_keeps_legacy_without_sql(self):
        with patch.object(storage, 'RegionalAccessRepository') as repo:
            self.assertFalse(storage.enabled())
            with storage.operation() as value: self.assertIsNone(value)
            repo.assert_not_called()

    def test_both_flags_required_and_exact(self):
        self.select()
        self.assertTrue(storage.enabled())
        for path in (self.config, self.required):
            raw = path.read_bytes()
            path.unlink()
            with self.assertRaises(RegionalAccessError): storage.enabled()
            path.write_bytes(raw)
        for raw in ('{}', '{"version":true}', '{"version":1,"version":1}',
                    '{"version":1,"extra":0}', 'null', '['):
            self.required.write_text(raw, encoding='utf-8')
            with self.assertRaises(RegionalAccessError): storage.enabled()

    def test_hml_or_other_machine_refused_even_with_flags(self):
        self.select()
        for env in ({'COMPUTERNAME': 'OTHER'}, {'SENTINEL_RUNTIME_MODE': 'hml'}):
            with patch.dict(os.environ, env), self.assertRaises(RegionalAccessError):
                storage.enabled()

    def test_directory_or_oversized_selection_refused(self):
        self.select()
        self.config.write_bytes(b' '*4097)
        with self.assertRaises(RegionalAccessError): storage.enabled()
        self.config.unlink(); self.config.mkdir()
        with self.assertRaises(RegionalAccessError): storage.enabled()

    def test_json_null_never_means_absent_selection(self):
        for path in (self.config, self.required):
            path.write_text('null', encoding='utf-8')
        with self.assertRaises(RegionalAccessError): storage.enabled()
        self.required.unlink()
        with self.assertRaises(RegionalAccessError): storage.enabled()


if __name__ == '__main__':
    unittest.main()
