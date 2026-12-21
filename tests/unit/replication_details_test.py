from copy import deepcopy
import base64
import json
import os
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from flask import Flask, render_template

from core.secret_store import SecretStoreError, _InterprocessFileLock
from scripts.replicacao import collect_ad_health as collector
from services import replication_details as reader
from services.replication_view import build_replication_view


HOST = "dc01.example.test"
DOMAIN = "example.test"
SUCCESS = "2026-12-11T10:00:00+00:00"
SOURCE = "CN=NTDS Settings,CN=DC01,CN=Servers,CN=Site"


def collected(value):
    return {"state": "collected", "value": value}


def worker_result(_directory, action, target, _timeout, *flags):
    if action == "Inventory":
        return collected({"controllers": collected([{"host": HOST, "site": "Site", "ntds_dn": SOURCE,
                                                     "global_catalog": True, "read_only": False}]),
                          "roles": collected({"PDC Emulator": HOST, "RID Master": HOST})})
    if action == "Replication":
        return collected({"failures": collected([]), "queue": collected(0)})
    if action == "Probe":
        return {**collected({"DNS": collected(["192.0.2.8"]), "Ping": collected(True),
                             "LDAP TCP 389": collected(True), "ADWS TCP 9389": collected(True),
                             "SMB TCP 445": collected(True)}),
                "availability": collected(True)}
    if action == "Infrastructure":
        if target != HOST or flags[:2] != ("-IsGlobalCatalog", "-ProbeBase64"):
            raise AssertionError("The controller must be queried with its inventory flags")
        probe = json.loads(base64.b64decode(flags[2]))
        return collected({**probe["value"]})
    if action == "Shares":
        return collected({"SYSVOL": collector.inconclusive("access_denied"), "NETLOGON": collected(True)})
    if action == "DCDiag":
        if flags != ("-IsRidMaster",):
            raise AssertionError("RID diagnostics must be scoped to the role holder")
        return collected({"exit_code": 1, "output": "<img src=x onerror=alert(1)>", "tests": ["RidManager"],
                          "passed_tests": [], "failed_tests": ["RidManager"], "truncated": False})
    if action == "Summary":
        return collected({"exit_code": 0, "output": "Source DSA largest delta fails/total %% error\nDC01 01m:00s 0 / 3 0\n"})
    native = {"exit_code": 0, "output": "Sample", "truncated": False}
    return collected({"offset": collected(native)})


class ReplicationDetailsTest(unittest.TestCase):
    def test_older_dcdiag_report_exposes_both_table_statuses(self):
        dc = {"dcdiag": collected({
            "test_results": [{"name": "Advertising", "state": "failed"}],
            "output": "SIRIUS passed test Connectivity\r\nSIRIUS failed test Advertising\r\n",
        })}
        statuses = reader._diagnostic_statuses(dc)
        self.assertEqual(statuses["Connectivity"]["state"], "passed")
        self.assertEqual(statuses["Advertising"]["state"], "failed")

    def test_view_hides_restricted_diagnostics_and_keeps_their_original_evidence(self):
        with patch.object(collector, "invoke_worker", side_effect=worker_result):
            collector.collect(self.options, self.directory)
        report = reader.read_report(self.path)
        report["snapshot"]["controllers"][0]["dcdiag"] = collected({
            "test_results": [
                {"name": "Services", "state": "inconclusive", "reason": "access_denied"},
                {"name": "Advertising", "state": "failed"},
            ],
            "output": "Starting test: Advertising\nRPC error 1722\nfailed test Advertising",
        })
        collector.publish(self.path, report)
        original = self.path.read_bytes()
        with patch.object(reader, "STATE_DIR", self.directory):
            projected = reader.load_replication_details()
        tests = projected["snapshot"]["controllers"][0]["visible_diagnostic_tests"]
        self.assertEqual([test["name"] for test in tests], ["Advertising"])
        self.assertIn("1722", tests[0]["message"])
        self.assertEqual(self.path.read_bytes(), original)

    def test_denied_diagnostics_are_inconclusive_and_confirmed_failures_remain_problems(self):
        result = collected({"failed_tests": ["Services"], "test_results": [
            {"name": "Services", "state": "inconclusive", "reason": "access_denied"}
        ]})
        classified = collector.read_native_result(result, dcdiag=True)
        self.assertEqual(classified["state"], "inconclusive")
        self.assertEqual(classified["reason"], "access_denied")
        result["value"]["test_results"].append({"name": "Replications", "state": "failed"})
        self.assertEqual(collector.read_native_result(result, dcdiag=True)["health"], "problem")

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.options = collector.parse_args(["--domain", DOMAIN, "--include-diagnostics"])
        self.path = self.directory / "report.json"

    def test_domain_collection_visits_all_controllers_and_keeps_other_results_after_timeout(self):
        other = "dc02.example.test"
        calls = []

        def domain_worker(directory, action, target, timeout, *flags):
            calls.append((action, target))
            result = worker_result(directory, action, HOST, timeout, *flags)
            if action == "Inventory":
                result["value"]["controllers"]["value"].append({
                    "host": other, "site": "Other", "global_catalog": True,
                    "ntds_dn": "CN=NTDS Settings,CN=DC02,CN=Servers,CN=Other",
                })
            if action == "Replication" and target == other:
                return collector.inconclusive("timeout")
            return result

        options = collector.parse_args(["--domain", DOMAIN])
        with patch.object(collector, "invoke_worker", side_effect=domain_worker):
            attempt = collector.collect(options, self.directory)
        report = reader.read_report(self.path)
        self.assertEqual(attempt["state"], "partial")
        self.assertEqual(report["snapshot"]["covered"], 1)
        self.assertEqual(len(report["snapshot"]["controllers"]), 2)
        self.assertEqual(report["snapshot"]["controllers"][1]["failures"]["reason"], "timeout")
        self.assertIn(("Infrastructure", other), calls)
        self.assertIn(("Replication", HOST), calls)
        self.assertFalse((self.directory / "pilot").exists())

    def test_collection_publishes_typed_evidence_and_escapes_diagnostics(self):
        with patch.object(collector, "invoke_worker", side_effect=worker_result):
            attempt = collector.collect(self.options, self.directory)
        self.assertEqual(attempt["state"], "partial")
        report = reader.read_report(self.path)
        self.assertEqual(report["snapshot"]["covered"], 1)
        dc = report["snapshot"]["controllers"][0]
        self.assertNotIn("ntds_dn", dc)
        self.assertNotIn("partners", dc)
        self.assertEqual(dc["queue"]["value"], 0)
        self.assertEqual(dc["dcdiag"]["health"], "problem")
        self.assertEqual(report["snapshot"]["domains"][0]["pdc"], HOST)

        app = Flask(__name__, template_folder=str(reader.STATE_DIR.parents[1] / "templates"))
        with app.app_context(), patch.object(reader, "STATE_DIR", self.directory):
            html = render_template("replication_details.html", replication=build_replication_view({}),
                                   replication_details=reader.load_replication_details())
        for content in ("Parcial", HOST, "replication-card-grid",
                        "Operações na fila", "Horário do PDC", "replication-status"):
            self.assertIn(content, html)
        self.assertNotIn("Acesso insuficiente", html)
        self.assertNotIn("Serviço de horário", html)
        self.assertNotIn("<img src=x", html)

    def test_unavailable_hosts_skip_expensive_queries_and_keep_their_reason(self):
        for reason in ("dns_unresolved", "controller_unreachable", "probe_timeout", "probe_failed"):
            with self.subTest(reason=reason):
                calls = []

                def unavailable_worker(directory, action, target, timeout, *flags):
                    calls.append(action)
                    if action == "Probe":
                        if reason in {"probe_timeout", "probe_failed"}:
                            self.assertLessEqual(timeout, 10)
                            return collector.inconclusive("timeout" if reason == "probe_timeout" else "worker_failed")
                        return {**collected({"DNS": collected(["192.0.2.8"])}),
                                "availability": collector.inconclusive(reason)}
                    if action in {"Infrastructure", "Shares", "Replication", "DCDiag", "Time"}:
                        self.fail("Unavailable host must not start expensive queries")
                    return worker_result(directory, action, target, timeout, *flags)

                with patch.object(collector, "invoke_worker", side_effect=unavailable_worker):
                    attempt = collector.collect(self.options, self.directory)
                self.assertEqual(attempt["state"], "partial")
                report = reader.read_report(self.path)
                self.assertEqual(report["snapshot"]["covered"], 0)
                dc = report["snapshot"]["controllers"][0]
                for field in ("failures", "queue", "dcdiag"):
                    self.assertEqual(dc[field]["reason"], reason)
                self.assertEqual(report["snapshot"]["domains"][0]["time"]["offset"]["reason"], reason)
                self.assertEqual(calls, ["Inventory", "Probe", "Summary"])
                with patch.object(reader, "STATE_DIR", self.directory):
                    projected = reader.load_replication_details()
                self.assertIn(reader.AVAILABILITY_REASONS[reason], projected["operational_errors"][0])

    def test_blocked_ping_does_not_skip_a_host_with_service_response(self):
        calls = []

        def responsive_worker(directory, action, target, timeout, *flags):
            calls.append(action)
            if action == "Probe":
                return {**collected({"Ping": collected(False), "LDAP TCP 389": collected(True),
                                     "ADWS TCP 9389": collected(True)}), "availability": collected(True)}
            return worker_result(directory, action, target, timeout, *flags)

        with patch.object(collector, "invoke_worker", side_effect=responsive_worker):
            collector.collect(self.options, self.directory)
        self.assertEqual(calls, ["Inventory", "Probe", "Infrastructure", "Replication", "DCDiag", "Time", "Summary"])
        self.assertEqual(reader.read_report(self.path)["snapshot"]["covered"], 1)

    def test_closed_service_only_skips_its_dependent_queries(self):
        for service, skipped, expected_reason in (("ADWS TCP 9389", "Replication", "adws_unavailable"),
                                                   ("LDAP TCP 389", "DCDiag", "ldap_unavailable")):
            with self.subTest(service=service):
                calls = []

                def service_worker(directory, action, target, timeout, *flags):
                    calls.append(action)
                    if action == "Probe":
                        checks = {"LDAP TCP 389": collected(True), "ADWS TCP 9389": collected(True)}
                        checks[service] = collected(False)
                        return {**collected(checks), "availability": collected(True)}
                    return worker_result(directory, action, target, timeout, *flags)

                with patch.object(collector, "invoke_worker", side_effect=service_worker):
                    collector.collect(self.options, self.directory)
                self.assertNotIn(skipped, calls)
                self.assertIn("DCDiag" if skipped == "Replication" else "Replication", calls)
                self.assertIn("Time", calls)
                dc = reader.read_report(self.path)["snapshot"]["controllers"][0]
                self.assertEqual(dc["failures" if skipped == "Replication" else "dcdiag"]["reason"], expected_reason)

    def test_share_timeout_preserves_probes_and_other_queries(self):
        calls = []

        def slow_shares_worker(directory, action, target, timeout, *flags):
            calls.append(action)
            if action == "Shares":
                self.assertLessEqual(timeout, 8)
                return collector.inconclusive("timeout")
            return worker_result(directory, action, target, timeout, *flags)

        with patch.object(collector, "invoke_worker", side_effect=slow_shares_worker):
            collector.collect(self.options, self.directory)
        dc = reader.read_report(self.path)["snapshot"]["controllers"][0]
        checks = dc["infrastructure"]["value"]
        self.assertEqual(checks["SYSVOL"]["reason"], "shares_timeout")
        self.assertEqual(checks["NETLOGON"]["reason"], "shares_timeout")
        self.assertIs(checks["SMB TCP 445"]["value"], True)
        self.assertEqual(checks["DNS"]["value"], ["192.0.2.8"])
        self.assertEqual(dc["failures"]["state"], "collected")
        self.assertIn("DCDiag", calls)
        self.assertIn("Time", calls)

    def test_every_stage_failure_is_contained_and_recorded(self):
        for stage in ("Infrastructure", "Shares", "Replication", "DCDiag", "Time"):
            for reason in ("timeout", "worker_failed", "access_denied"):
                with self.subTest(stage=stage, reason=reason):
                    def failing_worker(directory, action, target, timeout, *flags):
                        if action == stage:
                            return collector.inconclusive(reason)
                        return worker_result(directory, action, target, timeout, *flags)

                    with patch.object(collector, "invoke_worker", side_effect=failing_worker):
                        attempt = collector.collect(self.options, self.directory)
                    self.assertEqual(attempt["state"], "partial")
                    report = reader.read_report(self.path)
                    self.assertIsNotNone(report["snapshot"])
                    event = next(step for step in attempt["steps"] if step["action"] == stage)
                    self.assertEqual(event["reason"], reason)
                    self.assertGreaterEqual(event["duration_seconds"], 0)
                    dc = report["snapshot"]["controllers"][0]
                    self.assertTrue(dc["infrastructure"]["value"]["ADWS TCP 9389"]["value"])
                    if stage == "Replication":
                        self.assertEqual(dc["failures"]["reason"], reason)
                    else:
                        self.assertEqual(dc["failures"]["state"], "collected")

    def test_smb_only_response_with_slow_shares_skips_ad_queries(self):
        calls = []

        def smb_only_worker(directory, action, target, timeout, *flags):
            calls.append(action)
            if action == "Probe":
                return {**collected({"DNS": collected(["192.0.2.8"]), "Ping": collected(False),
                                     "LDAP TCP 389": collected(False), "RPC TCP 135": collected(False),
                                     "ADWS TCP 9389": collected(False), "SMB TCP 445": collected(True)}),
                        "availability": collected(True)}
            if action == "Shares":
                self.assertLessEqual(timeout, 8)
                return collector.inconclusive("timeout")
            if action in {"Replication", "DCDiag"}:
                self.fail("SMB alone does not justify ADWS/LDAP queries")
            return worker_result(directory, action, target, timeout, *flags)

        with patch.object(collector, "invoke_worker", side_effect=smb_only_worker):
            collector.collect(self.options, self.directory)
        dc = reader.read_report(self.path)["snapshot"]["controllers"][0]
        self.assertEqual(dc["failures"]["reason"], "adws_unavailable")
        self.assertEqual(dc["dcdiag"]["reason"], "ldap_unavailable")
        self.assertEqual(dc["infrastructure"]["value"]["SYSVOL"]["reason"], "shares_timeout")
        self.assertEqual(calls, ["Inventory", "Probe", "Infrastructure", "Shares", "Time", "Summary"])

    def test_closed_smb_skips_shares_without_skipping_ad(self):
        calls = []

        def closed_smb_worker(directory, action, target, timeout, *flags):
            calls.append(action)
            result = worker_result(directory, action, target, timeout, *flags)
            if action == "Probe":
                result["value"]["SMB TCP 445"] = collected(False)
            return result

        with patch.object(collector, "invoke_worker", side_effect=closed_smb_worker):
            collector.collect(self.options, self.directory)
        self.assertNotIn("Shares", calls)
        self.assertIn("Replication", calls)
        self.assertIn("DCDiag", calls)
        dc = reader.read_report(self.path)["snapshot"]["controllers"][0]
        self.assertEqual(dc["infrastructure"]["value"]["SYSVOL"]["reason"], "smb_unavailable")

    def test_malformed_probe_cannot_authorize_remote_queries(self):
        for availability in ({}, collected(False), collected("true")):
            with self.subTest(availability=availability):
                calls = []

                def malformed_worker(directory, action, target, timeout, *flags):
                    calls.append(action)
                    if action == "Probe":
                        return {**collected({}), "availability": availability}
                    return worker_result(directory, action, target, timeout, *flags)

                with patch.object(collector, "invoke_worker", side_effect=malformed_worker):
                    collector.collect(self.options, self.directory)
                self.assertEqual(calls, ["Inventory", "Probe", "Summary"])
                dc = reader.read_report(self.path)["snapshot"]["controllers"][0]
                self.assertEqual(dc["failures"]["reason"], "probe_failed")

    def test_nonzero_failures_and_queue_are_visible_as_problems(self):
        for field in ("failures", "queue"):
            with self.subTest(field=field):
                def problem_worker(directory, action, target, timeout, *flags):
                    result = worker_result(directory, action, target, timeout, *flags)
                    if action == "Replication":
                        result["value"][field] = collected(3 if field == "queue" else [
                            {"source": SOURCE, "first_failure": SUCCESS, "count": 2, "error_code": 1722}])
                    return result

                with patch.object(collector, "invoke_worker", side_effect=problem_worker):
                    collector.collect(self.options, self.directory)
                with patch.object(reader, "STATE_DIR", self.directory):
                    details = reader.load_replication_details()
                app = Flask(__name__, template_folder=str(reader.STATE_DIR.parents[1] / "templates"))
                with app.app_context():
                    html = render_template("replication_details.html", replication=build_replication_view({}),
                                           replication_details=details)
                self.assertIn('data-health="problem"', html)
                if field == "failures":
                    self.assertEqual(details["snapshot"]["controllers"][0]["failures"]["value"][0]["source_host"], HOST)

    def test_native_time_samples_do_not_hide_errors_behind_exit_zero(self):
        for output, code, expected in (("sample +00.001s", 0, None),
                                       ("sample\nerror: 0x80072733", 0, "ntp_sample_failed"),
                                       ("Access is denied. (0x80070005)", 0, "access_denied"),
                                       ("", 0, "native_result_inconclusive"),
                                       ("utility failed", 1, "native_result_inconclusive")):
            with self.subTest(output=output):
                result = collector.read_native_result(collected({"output": output, "exit_code": code}))
                self.assertEqual(result.get("reason"), expected)
                self.assertEqual(result["value"]["output"], output)

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell and Job Object required")
    def test_real_probe_and_share_timeouts_stop_processes_and_follow_the_plan(self):
        fake_worker = self.directory / "slow-worker.ps1"
        fake_worker.write_text("param($Action,$Target,$StartGate)\n"
                               "while (-not (Test-Path -LiteralPath $StartGate)) { Start-Sleep -Milliseconds 10 }\n"
                               "Start-Sleep -Seconds 30\n", encoding="utf-8-sig")
        original_invoke = collector.invoke_worker
        for stage in ("Probe", "Shares"):
            with self.subTest(stage=stage):
                calls = []

                def real_timeout(directory, action, target, timeout, *flags):
                    calls.append(action)
                    if action == stage:
                        with patch.object(collector, "WORKER", fake_worker):
                            started = time.monotonic()
                            result = original_invoke(directory, action, target, 1)
                        self.assertLess(time.monotonic() - started, 8)
                        return result
                    return worker_result(directory, action, target, timeout, *flags)

                with patch.object(collector, "invoke_worker", side_effect=real_timeout):
                    collector.collect(self.options, self.directory)
                if stage == "Probe":
                    self.assertEqual(calls, ["Inventory", "Probe", "Summary"])
                else:
                    self.assertIn("Replication", calls)
                    self.assertIn("DCDiag", calls)

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell required")
    def test_parallel_tcp_probe_with_real_open_and_closed_loopback_ports(self):
        script = self.directory / "tcp-check.ps1"
        script.write_text(r'''param($Worker)
$ErrorActionPreference = 'Stop'
$tokens=$null; $parseErrors=$null
$ast=[System.Management.Automation.Language.Parser]::ParseFile($Worker,[ref]$tokens,[ref]$parseErrors)
if ($parseErrors.Count) { throw 'Invalid worker syntax' }
$fn=$ast.Find({param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Test-ControllerPorts'},$true)
Invoke-Expression $fn.Extent.Text
$open=[System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback,0)
$closed=[System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback,0)
try {
    $open.Start(); $closed.Start(); $closedPort=$closed.LocalEndpoint.Port; $closed.Stop()
    Test-ControllerPorts '127.0.0.1' ([ordered]@{Open=$open.LocalEndpoint.Port;Closed=$closedPort}) | ConvertTo-Json -Compress -Depth 4
} finally { $open.Stop(); $closed.Stop() }
''', encoding="utf-8-sig")
        executable = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        result = subprocess.run([str(executable), "-NoProfile", "-NonInteractive", "-File", str(script),
                                 "-Worker", str(collector.WORKER)], capture_output=True, text=True, timeout=15,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, result.stderr)
        checks = json.loads(result.stdout)
        self.assertIs(checks["Open"]["value"], True)
        self.assertIs(checks["Closed"]["value"], False)

    def test_pilot_cannot_overwrite_the_page_snapshot_and_failed_full_run_preserves_it(self):
        with patch.object(collector, "invoke_worker", side_effect=worker_result):
            collector.collect(self.options, self.directory)
            original = self.path.read_bytes()
            options = collector.parse_args(["--domain", DOMAIN, "--controller", HOST])
            pilot = collector.collect(options, self.directory)
        self.assertEqual(pilot["state"], "partial")
        self.assertTrue((self.directory / "pilot" / "report.json").exists())
        self.assertEqual(self.path.read_bytes(), original)
        snapshot = deepcopy(reader.read_report(self.path)["snapshot"])

        with patch.object(collector, "invoke_worker", return_value=collector.inconclusive("module_missing")):
            attempt = collector.collect(self.options, self.directory)
        self.assertEqual(attempt["reason"], "module_missing")
        self.assertEqual(reader.read_report(self.path)["snapshot"], snapshot)

    def test_run_stops_at_the_global_deadline_and_concurrent_collection_is_rejected(self):
        with _InterprocessFileLock(self.directory / "collector.lock", timeout=0):
            with self.assertRaises(SecretStoreError):
                collector.collect(self.options, self.directory)
        self.assertFalse(self.path.exists())
        with patch.object(collector, "invoke_worker", side_effect=worker_result), \
                patch.object(collector, "monotonic", side_effect=[0, 1, 1800]):
            attempt = collector.collect(self.options, self.directory)
        self.assertEqual(attempt["reason"], "deadline")
        self.assertIsNone(reader.read_report(self.path)["snapshot"])

    def test_rejects_dates_without_timezone(self):
        self.assertIsNone(reader.observed_time("2026-12-11T10:00:00"))

    def test_invalid_cache_and_expired_attempt_are_safe_for_the_page(self):
        self.path.write_text('{"version":2}', encoding="utf-8")
        with patch.object(reader, "STATE_DIR", self.directory):
            self.assertIsNone(reader.load_replication_details())
            collector.publish(self.path, {"version": 1, "snapshot": None, "attempt":
                                          {"state": "running", "started_at": SUCCESS, "deadline_at": SUCCESS}})
            report = reader.load_replication_details()
            self.assertEqual(report["attempt"]["reason"], "interrupted")
            self.assertEqual(reader.read_report(self.path)["attempt"]["state"], "running")

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell and Job Object required")
    def test_powershell_infrastructure_reuses_probe_without_contacting_unavailable_host(self):
        reason = "controller_unreachable"
        probe = {**collected({name: collector.inconclusive(reason) for name in
                             ("DNS", "Ping", "RPC TCP 135", "LDAP TCP 389", "SMB TCP 445", "ADWS TCP 9389",
                              "DNS TCP 53", "Kerberos TCP 88", "LDAPS TCP 636", "Global Catalog TCP 3268")}),
                 "availability": collector.inconclusive(reason)}
        encoded = base64.b64encode(json.dumps(probe).encode("utf-8")).decode("ascii")
        result = collector.invoke_worker(self.directory, "Infrastructure", HOST, 20,
                                         "-IsGlobalCatalog", "-ProbeBase64", encoded)
        self.assertEqual(result["state"], "collected", result)
        self.assertEqual(result["availability"], probe["availability"])
        self.assertEqual(len(result["value"]), 13)
        self.assertTrue(all(check["reason"] == reason for check in result["value"].values()))

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell and Job Object required")
    def test_powershell_worker_collects_only_failures_and_queue_and_enforces_timeout(self):
        module = self.directory / "ActiveDirectory"
        module.mkdir()
        (module / "ActiveDirectory.psm1").write_text(
            """function Get-ADReplicationPartnerMetadata {
                throw 'Discarded query must never run'
            }
            function Get-ADReplicationFailure { param($Target, $Scope) }
            function Get-ADReplicationQueueOperation { param($Server) }
            """,
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"PSModulePath": str(self.directory) + os.pathsep + os.environ.get("PSModulePath", "")}):
            result = collector.invoke_worker(self.directory, "Replication", HOST, 20)
        self.assertEqual(result["state"], "collected", result)
        self.assertEqual(result["value"]["failures"]["value"], [])
        self.assertEqual(result["value"]["queue"]["value"], 0)
        self.assertEqual(set(result["value"]), {"failures", "queue"})
        module_file = module / "ActiveDirectory.psm1"
        module_file.write_text(module_file.read_text(encoding="utf-8").replace(
            "param($Target, $Scope) }", "param($Target, $Scope) Start-Sleep -Seconds 20 }"
        ), encoding="utf-8")
        with patch.dict(os.environ, {"PSModulePath": str(self.directory) + os.pathsep + os.environ.get("PSModulePath", "")}):
            timeout = collector.invoke_worker(self.directory, "Replication", HOST, 2)
        self.assertEqual(timeout, collector.inconclusive("timeout"))


if __name__ == "__main__":
    unittest.main()
