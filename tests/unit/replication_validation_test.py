from copy import deepcopy
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.replicacao import collect_ad_health as collector
from scripts.replicacao import validate_rigel as validation
from services.replication_details import read_report
from tests.unit.replication_details_test import DOMAIN, worker_result


class ReplicationValidationTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def report(self, worker=worker_result):
        options = collector.parse_args(["--domain", DOMAIN, "--include-diagnostics"])
        with patch.object(collector, "invoke_worker", side_effect=worker):
            collector.collect(options, self.directory)
        return read_report(self.directory / "report.json")

    def test_manifest_detects_changed_and_missing_files(self):
        source = self.directory / "file.txt"
        source.write_text("original", encoding="utf-8")
        manifest = {source.name: hashlib.sha256(source.read_bytes()).hexdigest()}
        (self.directory / "Manifesto.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.assertEqual(validation.check_manifest(self.directory)["state"], "passed")
        source.write_text("changed", encoding="utf-8")
        self.assertEqual(validation.check_manifest(self.directory)["changed"], [source.name])
        source.unlink()
        self.assertEqual(validation.check_manifest(self.directory)["state"], "failed")

    def test_collection_audit_detects_calls_after_closed_ports_and_missing_timings(self):
        report = self.report()
        self.assertEqual(validation.verify_collection(report)["state"], "passed")
        for port in ("ADWS TCP 9389", "LDAP TCP 389", "SMB TCP 445"):
            with self.subTest(port=port):
                changed = deepcopy(report)
                changed["snapshot"]["controllers"][0]["infrastructure"]["value"][port]["value"] = False
                self.assertEqual(validation.verify_collection(changed)["state"], "failed")
        report["attempt"]["steps"] = []
        self.assertEqual(validation.verify_collection(report)["violations"], [{"reason": "step_timings_missing"}])

    def test_partial_collection_passes_audit_when_unavailable_queries_are_skipped(self):
        def unavailable_worker(directory, action, target, timeout, *flags):
            if action == "Probe":
                return collector.inconclusive("timeout")
            return worker_result(directory, action, target, timeout, *flags)

        report = self.report(unavailable_worker)
        result = validation.verify_collection(report)
        self.assertEqual(result["state"], "passed")
        self.assertEqual(result["collection_state"], "partial")
        self.assertEqual(result["covered"], 0)
        report["attempt"]["steps"].append({"action": "Replication", "target":
            report["snapshot"]["controllers"][0]["host"], "limit_seconds": 45, "duration_seconds": 1})
        self.assertEqual(validation.verify_collection(report)["state"], "failed")

    def test_result_recorder_keeps_all_subtests_and_their_failures(self):
        class Example(unittest.TestCase):
            def runTest(self):
                for value in (1, 2):
                    with self.subTest(value=value):
                        self.assertEqual(value, 1)

        result = validation.RecordedResult()
        Example().run(result)
        self.assertFalse(result.wasSuccessful())
        self.assertEqual(result.cases[0]["state"], "failed")
        self.assertEqual([case["state"] for case in result.cases[0]["scenarios"]], ["passed", "failed"])


if __name__ == "__main__":
    unittest.main()
