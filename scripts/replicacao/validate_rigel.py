"""Run the portable regression battery and one live collection into a single JSON."""

import argparse
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import socket
import subprocess
import tempfile
from time import monotonic
import unittest

from scripts.replicacao import collect_ad_health as collector
from services import replication_details as reader


ROOT = Path(__file__).resolve().parents[2]


class RecordedResult(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.cases = []

    def startTest(self, test):
        super().startTest(test)
        self.started = monotonic()
        self.current = {"name": test.id(), "state": "passed", "scenarios": []}

    def stopTest(self, test):
        self.current["duration_seconds"] = round(monotonic() - self.started, 3)
        self.cases.append(self.current)
        super().stopTest(test)

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        case = {"name": str(subtest), "state": "failed" if err else "passed"}
        if err:
            case["detail"] = self._exc_info_to_string(err, test)[-4000:]
            self.current["state"] = "failed"
        self.current["scenarios"].append(case)

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self.current.update(state="failed", detail=self._exc_info_to_string(err, test)[-4000:])

    def addError(self, test, err):
        super().addError(test, err)
        self.current.update(state="failed", detail=self._exc_info_to_string(err, test)[-4000:])

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.current.update(state="skipped", detail=reason)


def run_tests():
    suite = unittest.defaultTestLoader.loadTestsFromNames([
        "tests.unit.replication_details_test", "tests.unit.replication_validation_test",
        "tests.unit.replication_unified_test"])
    result = RecordedResult()
    with redirect_stdout(io.StringIO()):
        suite.run(result)
    return {"state": "passed" if result.wasSuccessful() else "failed", "tests": result.testsRun,
            "scenarios": sum(len(case["scenarios"]) or 1 for case in result.cases),
            "skipped": len(result.skipped), "cases": result.cases}


def check_manifest(root):
    try:
        manifest = json.loads((root / "Manifesto.json").read_text(encoding="utf-8"))
        changed = []
        for name, expected in manifest.items():
            path = (root / name).resolve()
            if not path.is_relative_to(root.resolve()) or not path.is_file():
                changed.append(name)
            elif hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                changed.append(name)
        return {"state": "failed" if changed else "passed", "files": len(manifest), "changed": changed}
    except (OSError, ValueError, TypeError):
        return {"state": "failed", "reason": "manifest_unavailable"}


def prerequisites(root):
    executable = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    source = r'''param($Worker)
$ErrorActionPreference='Stop'
$tokens=$null; $parseErrors=$null
$null=[System.Management.Automation.Language.Parser]::ParseFile($Worker,[ref]$tokens,[ref]$parseErrors)
@{worker_syntax=($parseErrors.Count -eq 0);active_directory=[bool](Get-Module -ListAvailable ActiveDirectory);
dcdiag=[bool](Get-Command dcdiag.exe -CommandType Application -ErrorAction SilentlyContinue);
w32tm=[bool](Get-Command w32tm.exe -CommandType Application -ErrorAction SilentlyContinue);
repadmin=[bool](Get-Command repadmin.exe -CommandType Application -ErrorAction SilentlyContinue);
powershell=$PSVersionTable.PSVersion.ToString()} | ConvertTo-Json -Compress
'''
    try:
        with tempfile.TemporaryDirectory(prefix="sentinel-preflight-") as temporary:
            path = Path(temporary) / "check.ps1"
            path.write_text(source, encoding="utf-8-sig")
            result = subprocess.run([str(executable), "-NoProfile", "-NonInteractive", "-File", str(path),
                                     "-Worker", str(root / "scripts/replicacao/Collect-AdReplication.ps1")],
                                    capture_output=True, text=True, timeout=30,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
        value = json.loads(result.stdout)
        value["state"] = "passed" if result.returncode == 0 and all(
            value.get(key) is True for key in ("worker_syntax", "active_directory", "dcdiag", "w32tm", "repadmin")) else "failed"
        return value
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {"state": "failed", "reason": type(exc).__name__}


def verify_collection(report):
    snapshot = report.get("snapshot")
    if not snapshot or report["attempt"]["state"] == "failed":
        return {"state": "failed", "reason": "no_current_snapshot"}
    if reader.observed_time(snapshot["finished_at"]) < reader.observed_time(report["attempt"]["started_at"]):
        return {"state": "failed", "reason": "previous_snapshot_preserved"}
    steps = report["attempt"].get("steps", [])
    violations = [] if steps else [{"reason": "step_timings_missing"}]
    if not isinstance(snapshot.get("summary", {}).get("value"), dict):
        violations.append({"reason": "summary_not_recognized"})
    for dc in snapshot["controllers"]:
        host = dc["host"]
        actions = {step["action"] for step in steps if step["target"].lower() == host.lower()}
        infrastructure = dc["infrastructure"]
        checks = infrastructure.get("value", {})
        if infrastructure.get("availability", {}).get("state") == "inconclusive":
            forbidden = actions & {"Infrastructure", "Shares", "Replication", "DCDiag", "Time"}
            if forbidden:
                violations.append({"host": host, "reason": "queries_after_inconclusive_probe", "actions": sorted(forbidden)})
        for label, action in (("ADWS TCP 9389", "Replication"), ("LDAP TCP 389", "DCDiag"), ("SMB TCP 445", "Shares")):
            if checks.get(label, {}).get("value") is False and action in actions:
                violations.append({"host": host, "reason": "query_after_closed_port", "action": action})
        if "partners" in dc:
            violations.append({"host": host, "reason": "discarded_partners_present"})
        if set(dc.get("dcdiag", {}).get("value", {}).get("tests", [])) & reader.RESTRICTED_DIAGNOSTICS:
            violations.append({"host": host, "reason": "restricted_diagnostics_present"})
    for step in steps:
        maximum = {"Probe": 10, "Shares": 8}.get(step["action"])
        if maximum and (step["limit_seconds"] > maximum or
                        step.get("duration_seconds", 0) > step["limit_seconds"] + 6):
            violations.append({"host": step["target"], "reason": "step_budget_exceeded", "action": step["action"]})
    return {"state": "failed" if violations else "passed", "violations": violations,
            "controllers": len(snapshot["controllers"]), "covered": snapshot["covered"],
            "collection_state": report["attempt"]["state"],
            "duration_seconds": round((reader.observed_time(report["attempt"]["finished_at"]) -
                                        reader.observed_time(report["attempt"]["started_at"])).total_seconds(), 2),
            "slowest_steps": sorted(steps, key=lambda step: step.get("duration_seconds", 0), reverse=True)[:12]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-only", action="store_true", help="Run simulations without contacting the domain")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if not args.local_only and (os.name != "nt" or socket.gethostname().split(".")[0].lower() != "rigel"):
        parser.error("Execute a bateria completa no Rigel.")
    started = datetime.now(timezone.utc)
    report = {"version": 1, "attempt": {"state": "failed", "reason": "validation_not_completed",
              "started_at": started.isoformat(), "deadline_at": (started + timedelta(minutes=35)).isoformat()},
              "snapshot": None}
    validation = {"started_at": started.isoformat(), "mode": "local" if args.local_only else "rigel",
                  "python": platform.python_version(), "manifest": check_manifest(ROOT)}
    print("1/3 - Executando a bateria automatizada...", flush=True)
    try:
        validation["automatic_tests"] = run_tests()
        print("2/3 - Conferindo requisitos...", flush=True)
        validation["prerequisites"] = prerequisites(ROOT)
        if args.local_only:
            validation["collection"] = {"state": "skipped", "reason": "local_only"}
        elif all(validation[key]["state"] == "passed" for key in ("manifest", "automatic_tests", "prerequisites")):
            print("3/3 - Executando uma coleta real de galaxia.local...", flush=True)
            options = collector.parse_args(["--domain", "galaxia.local", "--include-diagnostics"])
            attempt = collector.collect(options, ROOT / "instance/replication-ad")
            current = reader.read_report(ROOT / "instance/replication-ad/report.json")
            if current and current["attempt"]["started_at"] == attempt["started_at"]:
                report = current
                validation["collection"] = verify_collection(current)
                from services.replication_runtime import publish_compatibility
                validation["publication"] = publish_compatibility(current,
                    json_paths=[ROOT / "data/replicacao.json"],
                    html_paths=[ROOT / "output/replsummary_fragment.html"])
            else:
                validation["collection"] = {"state": "failed", "reason": "report_not_published"}
        else:
            validation["collection"] = {"state": "skipped", "reason": "preflight_failed"}
    except Exception as exc:
        validation["exception"] = type(exc).__name__
    finally:
        validation["finished_at"] = datetime.now(timezone.utc).isoformat()
        validation["state"] = "passed" if (validation.get("automatic_tests", {}).get("state") == "passed" and
            (args.local_only or all(validation.get(key, {}).get("state") == "passed"
             for key in ("manifest", "prerequisites", "collection"))) and
            (args.local_only or validation.get("publication", {}).get("state") == "completed")) else "failed"
        report["validation"] = validation
        output = args.output or ROOT / ("validacao-replicacao-ad-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".json")
        output.parent.mkdir(parents=True, exist_ok=True)
        collector.publish(output, report)
        print(f"Relatorio consolidado: {output}", flush=True)
        print(f"Bateria: {validation['state']}", flush=True)
    return 0 if validation["state"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
