"""Regressões da normalização real, sem inicializar integrações do Flask."""
import ast
from pathlib import Path
import re
import unittest

from services.firewall_releases import assess, version


tree = ast.parse(Path("web_config.py").read_text(encoding="utf-8-sig"))
node = next(item for item in tree.body
            if isinstance(item, ast.FunctionDef) and item.name == "_formatar_firmware_firewall")
namespace = {"re": re}
exec(compile(ast.Module(body=[node], type_ignores=[]), "web_config.py", "exec"), namespace)
normalize = namespace["_formatar_firmware_firewall"]


class FirmwareNormalizationTests(unittest.TestCase):
    def test_fortimanager_components_keep_zero_and_repetitions(self):
        for minor, patch in [(4, 13), (4, 4), (0, 13), (6, 0), (0, 0)]:
            with self.subTest(minor=minor, patch=patch):
                self.assertEqual(normalize({"os_ver": "7.0", "version": 700,
                                            "mr": minor, "patch": patch}), f"7.{minor}.{patch}")

    def test_complete_versions_and_metadata(self):
        for field in ("firmware", "firmware_version", "os_version", "os_ver", "version"):
            with self.subTest(field=field):
                self.assertEqual(normalize({field: "7.4.13", "mr": 6, "patch": 4}), "7.4.13")
        self.assertEqual(normalize({"os_ver": "7.0", "mr": 4, "patch": 13,
                                    "build": 2933, "maturity": "GA"}), "7.4.13, build2933 (GA)")
        self.assertEqual(normalize({"firmware": "v7.4.13, build2933 (GA)",
                                    "build": 2933, "maturity": "GA"}), "v7.4.13, build2933 (GA)")

    def test_legacy_components(self):
        self.assertEqual(normalize({"major": 7, "minor": 4, "patch_level": 4,
                                    "buildno": 0, "release_type": "GA"}), "7.4.4, build0 (GA)")
        self.assertEqual(normalize({"os_version": "7.4", "patch": 13}), "7.4.13")

    def test_invalid_data_does_not_invent_a_version(self):
        for payload in (None, {}, {"version": 700}, {"version": 700, "mr": 4, "patch": 13},
                        {"firmware": "7.0.4.13"}, {"os_ver": "7.0", "mr": "bad", "patch": 13}):
            with self.subTest(payload=payload):
                self.assertEqual(normalize(payload), "")

    def test_parser_and_assessment_use_real_normalized_family(self):
        firmware = normalize({"os_ver": "7.0", "version": 700, "mr": 4,
                              "patch": 13, "build": 2933})
        self.assertEqual(firmware, "7.4.13, build2933")
        self.assertEqual(version(firmware), (7, 4, 13))
        catalog = {"FG-60F": [(7, 0, 14), (7, 4, 13), (7, 4, 15), (7, 6, 13)]}
        result = assess(catalog, "FortiGate-60F", firmware)
        self.assertEqual(result["available_version"], "7.4.15")

    def test_parser_rejects_partial_four_component_versions(self):
        for value in ("7.0.4.13", "v7.0.4.13, build2933", "7.4.13.0", "7.4.13 . 0"):
            with self.subTest(value=value):
                self.assertIsNone(version(value))
                self.assertEqual(assess({"FG-60F": [(7, 0, 14)]}, "FG-60F", value)["state"], "unknown")
        for value in ("v7.4.13, build2933 (GA)", "7.4.13-b2933-GA"):
            self.assertEqual(version(value), (7, 4, 13))
