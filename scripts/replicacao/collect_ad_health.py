"""Collect a read-only AD check-up on Rigel and publish a private snapshot."""

import argparse
import base64
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
from time import monotonic, sleep

from core.secret_store import SecretStoreError, _InterprocessFileLock
from services.access_review_v1.process_guard import ProcessGuard
from services.replication_details import MAX_REPORT_BYTES, STATE_DIR, observed_time, read_report
from services.replication_summary import summary_observation


WORKER = Path(__file__).with_name("Collect-AdReplication.ps1")
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.IGNORECASE | re.ASCII)


class CollectionError(RuntimeError):
    pass


def dns_name(value):
    return (isinstance(value, str) and len(value) <= 253 and "." in value
            and all(LABEL.fullmatch(label) for label in value.split(".")))


def inconclusive(reason):
    return {"state": "inconclusive", "reason": reason}


def publish(path, report):
    encoded = json.dumps(report, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(encoded) > MAX_REPORT_BYTES:
        raise CollectionError("report_too_large")
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".replication-", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(4):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt == 3:
                    raise
                # A concurrent Windows reader can temporarily prevent replacement.
                sleep(0.05 * (2 ** attempt))
    finally:
        Path(temporary).unlink(missing_ok=True)


def invoke_worker(directory, action, target, timeout, *flags):
    executable = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    with tempfile.TemporaryDirectory(dir=directory, prefix=".worker-") as workspace:
        gate = Path(workspace) / "start"
        command = [str(executable), "-NoProfile", "-NonInteractive", "-File", str(WORKER),
                   "-Action", action, "-Target", target, "-StartGate", str(gate), *flags]
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW) as process:
            guard = None
            try:
                guard = ProcessGuard(process)
                gate.touch()
                output, _ = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                guard.close()
                process.communicate(timeout=5)
                return inconclusive("timeout")
            finally:
                if guard is not None:
                    guard.close()
                if process.poll() is None:
                    process.kill()

    if process.returncode:
        return inconclusive("worker_failed")
    try:
        result = json.loads(output)
        if result["state"] == "collected" and isinstance(result["value"], dict):
            return result
        if result["state"] == "inconclusive" and isinstance(result.get("reason"), str):
            return result
    except (ValueError, TypeError, KeyError):
        pass
    return inconclusive("invalid_worker_result")


def observation(result, key, value_type):
    if result["state"] != "collected":
        return inconclusive(result["reason"])
    item = result["value"].get(key)
    if isinstance(item, dict):
        if item.get("state") == "collected" and type(item.get("value")) is value_type:
            return item
        if item.get("state") == "inconclusive" and isinstance(item.get("reason"), str):
            return item
    return inconclusive("invalid_worker_result")


def has_collection_gap(value):
    if isinstance(value, dict):
        return value.get("state") == "inconclusive" or any(map(has_collection_gap, value.values()))
    return isinstance(value, list) and any(map(has_collection_gap, value))


def read_native_result(result, *, dcdiag=False):
    if result["state"] != "collected":
        return result
    native = result["value"]
    test_results = native.get("test_results", [])
    if dcdiag and test_results:
        if any(test["state"] == "failed" for test in test_results):
            return {**result, "health": "problem"}
        incomplete = [test for test in test_results if test["state"] == "inconclusive"]
        if incomplete:
            reason = "access_denied" if all(test.get("reason") == "access_denied" for test in incomplete) else "native_result_inconclusive"
            return {**result, "state": "inconclusive", "reason": reason}
    if "0x80070005" in native.get("output", "").lower():
        return {**result, "state": "inconclusive", "reason": "access_denied"}
    if not dcdiag and re.search(r"\berror:\s*0x[0-9a-f]+", native.get("output", ""), re.I):
        return {**result, "state": "inconclusive", "reason": "ntp_sample_failed"}
    if dcdiag and native.get("failed_tests"):
        return {**result, "health": "problem"}
    if native.get("exit_code") != 0 or not native.get("output"):
        return {**result, "state": "inconclusive", "reason": "native_result_inconclusive"}
    tests = native.get("tests", [])
    if dcdiag and (not tests or set(native.get("passed_tests", [])) != set(tests)):
        return {**result, "state": "inconclusive", "reason": "native_result_inconclusive"}
    return result


def build_snapshot(options, run):
    domains = []
    controllers = {}
    identities = {}
    seen_hosts = set()
    selected = set(options.controller)
    for domain in options.domain:
        result = run("Inventory", domain)
        inventory = observation(result, "controllers", list)
        roles = observation(result, "roles", dict)
        entries = inventory.get("value", [])
        if inventory["state"] == "collected" and not entries:
            inventory = inconclusive("no_controllers")
        record = {"name": domain, "inventory": {key: value for key, value in inventory.items() if key != "value"},
                  "roles": roles, "inventory_seconds": result["duration_seconds"]}
        domains.append(record)
        for entry in entries:
            host = entry.get("host") if isinstance(entry, dict) else None
            if not dns_name(host) or host.lower() in seen_hosts:
                record["inventory"] = inconclusive("invalid_worker_result")
                continue
            key = host.lower()
            seen_hosts.add(key)
            dn = entry.get("ntds_dn")
            if isinstance(dn, str) and dn:
                identity = dn.casefold()
                identities[identity] = host if identity not in identities else None
            if not selected or key in selected:
                controllers[key] = {k: v for k, v in entry.items() if k != "ntds_dn"}
                controllers[key]["domain"] = domain

    if selected - controllers.keys():
        raise CollectionError("pilot_controller_not_found")
    roles_by_domain = {domain["name"]: domain["roles"].get("value", {}) for domain in domains}

    for key, controller in sorted(controllers.items()):
        host = controller["host"]
        flags = ("-IsGlobalCatalog",) if controller.get("global_catalog") is True else ()
        probe = run("Probe", host, *flags)
        if probe["state"] != "collected":
            probe["availability"] = inconclusive("probe_timeout" if probe.get("reason") == "timeout" else "probe_failed")
        elif (probe.get("availability", {}).get("state") != "collected" or
              probe.get("availability", {}).get("value") is not True):
            probe["availability"] = inconclusive(probe.get("availability", {}).get("reason", "probe_failed"))
        if probe["availability"]["state"] == "collected":
            encoded = base64.b64encode(json.dumps(probe, ensure_ascii=False).encode("utf-8")).decode("ascii")
            infrastructure = run("Infrastructure", host, *flags, "-ProbeBase64", encoded)
            infrastructure["duration_seconds"] += probe["duration_seconds"]
        else:
            infrastructure = dict(probe)
            infrastructure["reason"] = probe["availability"]["reason"]
        # Preserve the independent probe even if later AD/SMB queries time out.
        checks = {**probe.get("value", {}), **infrastructure.get("value", {})}
        smb = checks.get("SMB TCP 445", {})
        if probe["availability"]["state"] == "collected" and smb.get("state") == "collected" and smb.get("value") is True:
            shares = run("Shares", host)
            infrastructure["duration_seconds"] += shares["duration_seconds"]
            for label in ("SYSVOL", "NETLOGON"):
                checks[label] = (inconclusive("shares_timeout") if shares.get("reason") == "timeout"
                                 else observation(shares, label, bool))
        elif probe["availability"]["state"] == "collected":
            for label in ("SYSVOL", "NETLOGON"):
                checks[label] = inconclusive("smb_unavailable" if smb.get("value") is False else "probe_failed")
        deferred = ["DNS", "Ping", "RPC TCP 135", "LDAP TCP 389", "SMB TCP 445", "ADWS TCP 9389",
                    "Consulta AD", "SYSVOL", "NETLOGON", "DNS TCP 53", "Kerberos TCP 88", "LDAPS TCP 636"]
        if controller.get("global_catalog") is True:
            deferred.append("Global Catalog TCP 3268")
        for label in deferred:
            checks.setdefault(label, inconclusive(infrastructure.get("reason", "invalid_worker_result")))
        infrastructure.update(state="collected", value=checks, availability=probe["availability"])
        controller["infrastructure_seconds"] = infrastructure["duration_seconds"]
        controller["infrastructure"] = infrastructure
        availability = infrastructure.get("availability", {})
        unavailable = availability.get("reason") if availability.get("state") == "inconclusive" else None
        adws = infrastructure.get("value", {}).get("ADWS TCP 9389", {})
        skip_reason = unavailable or ("adws_unavailable" if adws.get("state") == "collected" and adws.get("value") is False else None)
        if skip_reason:
            print(f"Replication - {host}: skipped ({skip_reason})", flush=True)
            result = {**inconclusive(skip_reason), "duration_seconds": 0}
        else:
            result = run("Replication", host)
        controller["replication_seconds"] = result["duration_seconds"]
        for field, value_type in (("failures", list), ("queue", int)):
            controller[field] = observation(result, field, value_type)
        for item in controller["failures"].get("value", []):
            item["source_host"] = identities.get(item["source"].casefold())

    covered = sum(dc["failures"]["state"] == "collected" and dc["queue"]["state"] == "collected"
                  for dc in controllers.values())
    if not controllers:
        reasons = [dc[field].get("reason") for dc in controllers.values()
                   for field in ("failures", "queue") if dc[field]["state"] != "collected"]
        if not reasons:
            reasons = [domain["inventory"].get("reason") for domain in domains]
        if len(set(reasons)) == 1 and reasons[0]:
            raise CollectionError(reasons[0])
        raise CollectionError("no_replication_data")

    if options.include_diagnostics:
        for key, controller in sorted(controllers.items()):
            availability = controller["infrastructure"].get("availability", {})
            ldap = controller["infrastructure"].get("value", {}).get("LDAP TCP 389", {})
            skip_reason = (availability.get("reason") if availability.get("state") == "inconclusive" else
                           ("ldap_unavailable" if ldap.get("state") == "collected" and ldap.get("value") is False else None))
            if skip_reason:
                controller["dcdiag"] = {**inconclusive(skip_reason), "duration_seconds": 0}
                print(f"DCDiag - {controller['host']}: skipped ({skip_reason})", flush=True)
                continue
            roles = roles_by_domain[controller["domain"]]
            flags = ("-IsRidMaster",) if str(roles.get("RID Master")).lower() == key else ()
            controller["dcdiag"] = read_native_result(run("DCDiag", controller["host"], *flags), dcdiag=True)
        for domain in domains:
            pdc = roles_by_domain[domain["name"]].get("PDC Emulator")
            if dns_name(pdc) and (not selected or pdc.lower() in selected):
                domain["pdc"] = pdc
                availability = controllers.get(pdc.lower(), {}).get("infrastructure", {}).get("availability", {})
                if availability.get("state") == "inconclusive":
                    result = {**inconclusive(availability["reason"]), "duration_seconds": 0}
                else:
                    result = run("Time", pdc)
                domain["time_seconds"] = result["duration_seconds"]
                domain["time"] = {"offset": read_native_result(observation(result, "offset", dict))}
            elif not selected:
                domain["time"] = {"status": inconclusive("pdc_not_identified")}

    summaries = []
    if not selected:
        for domain in domains:
            home = roles_by_domain[domain["name"]].get("PDC Emulator")
            flags = ("-HomeServer", home) if dns_name(home) else ()
            result = run("Summary", domain["name"], *flags)
            summary = summary_observation(result)
            summary["duration_seconds"] = result["duration_seconds"]
            summaries.append(summary)
    summary = summaries[0] if len(summaries) == 1 else None
    if len(summaries) > 1:
        payloads = [item["value"] for item in summaries if "value" in item]
        summary = {"state": "collected" if all(item["state"] == "collected" for item in summaries) else "inconclusive",
                   "reason": "summary_partial", "domains": summaries}
        if payloads:
            summary["value"] = {"timestamp": max(item["timestamp"] for item in payloads),
                                "servidores": [row for item in payloads for row in item["servidores"]],
                                "erros_operacionais": [error for item in payloads for error in item["erros_operacionais"]],
                                **{key: sum(item[key] for item in payloads) for key in
                                   ("total_servidores", "servidores_saudaveis", "servidores_problemas")}}
    return {"domains": domains, "controllers": [controllers[key] for key in sorted(controllers)],
            "covered": covered, "stale_after_minutes": options.stale_after_minutes,
            **({"summary": summary} if summary is not None else {}),
            "diagnostics_requested": options.include_diagnostics}


def collect(options, directory=STATE_DIR):
    directory.mkdir(parents=True, exist_ok=True)
    with _InterprocessFileLock(directory / "collector.lock", timeout=0):
        folder = directory / "pilot" if options.controller else directory
        folder.mkdir(exist_ok=True)
        path = folder / "report.json"
        previous = read_report(path)
        start = datetime.now(timezone.utc)
        deadline = monotonic() + options.deadline_seconds
        attempt = {"state": "running", "started_at": start.isoformat(),
                   "deadline_at": (start + timedelta(seconds=options.deadline_seconds + 5)).isoformat(),
                   "steps": []}
        report = {"version": 1, "attempt": attempt, "snapshot": previous["snapshot"] if previous else None}

        def run(action, target, *flags):
            print(f"{action} - {target}", flush=True)
            started = monotonic()
            remaining = deadline - started
            if remaining <= 0:
                raise CollectionError("deadline")
            limit = options.diagnostic_timeout if action in {"DCDiag", "Time", "Summary"} else options.step_timeout
            if action == "Probe":
                limit = min(options.step_timeout, 10)
            elif action == "Shares":
                limit = min(options.step_timeout, 8)
            step = {"action": action, "target": target, "limit_seconds": min(remaining, limit), "state": "running"}
            attempt["steps"].append(step)
            try:
                result = invoke_worker(directory, action, target, min(remaining, limit), *flags)
            except (OSError, subprocess.SubprocessError) as exc:
                step.update(state="failed", reason=type(exc).__name__)
                raise
            finished = monotonic()
            step.update(state=result["state"], duration_seconds=round(finished - started, 2))
            if result.get("reason"):
                step["reason"] = result["reason"]
            if finished >= deadline:
                raise CollectionError("deadline")
            result["duration_seconds"] = step["duration_seconds"]
            return result

        publish(path, report)
        try:
            snapshot = build_snapshot(options, run)
            snapshot["finished_at"] = datetime.now(timezone.utc).isoformat()
            snapshot["outcome"] = "partial" if has_collection_gap(snapshot) else "completed"
            attempt.update(state=snapshot["outcome"], finished_at=snapshot["finished_at"])
            publish(path, {**report, "snapshot": snapshot})
        except (CollectionError, OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as exc:
            reason = str(exc) if isinstance(exc, CollectionError) else "collector_failed"
            attempt.update(state="failed", reason=reason, finished_at=datetime.now(timezone.utc).isoformat())
            publish(path, report)
        return attempt


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--domain", action="append", required=True, help="DNS domain, repeat for each domain")
    parser.add_argument("--controller", action="append", default=[], help="DNS name for a pilot, repeat as needed")
    parser.add_argument("--include-diagnostics", action="store_true", help="Run DCDiag and PDC time diagnostics")
    parser.add_argument("--step-timeout", type=int, default=45)
    parser.add_argument("--diagnostic-timeout", type=int, default=120)
    parser.add_argument("--deadline-seconds", type=int, default=1800)
    parser.add_argument("--stale-after-minutes", type=int, default=60)
    options = parser.parse_args(argv)
    for field in ("domain", "controller"):
        names = getattr(options, field)
        if not all(dns_name(name) for name in names):
            parser.error(f"--{field} requires a fully qualified DNS name")
        setattr(options, field, tuple(dict.fromkeys(name.lower() for name in names)))
    for field, maximum in (("step_timeout", 600), ("diagnostic_timeout", 600),
                           ("deadline_seconds", 86400), ("stale_after_minutes", 1440)):
        if not 1 <= getattr(options, field) <= maximum:
            parser.error(f"--{field.replace('_', '-')} requires a value between 1 and {maximum}")
    return options


def main(argv=None):
    options = parse_args(argv)
    if os.name != "nt" or socket.gethostname().partition(".")[0].lower() != "rigel":
        print("A coleta detalhada deve ser executada no Rigel.", file=sys.stderr)
        return 2
    try:
        attempt = collect(options)
    except SecretStoreError:
        print("Já existe uma coleta de Replicação AD em andamento.", file=sys.stderr)
        return 3
    except OSError:
        print("Falha ao acessar o diretório privado da coleta.", file=sys.stderr)
        return 1
    print(json.dumps({key: value for key, value in attempt.items() if key != "steps"}, ensure_ascii=False))
    return 1 if attempt["state"] == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
