"""Read the private AD check-up published by the Rigel collector."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re


STATE_DIR = Path(__file__).resolve().parents[1] / "instance" / "replication-ad"
MAX_REPORT_BYTES = 10 * 1024 * 1024
ATTEMPT_STATES = {"running", "completed", "partial", "failed"}
CONNECTIVITY_RESULT = re.compile(r"^[^\r\n]*\b(passed|failed) test\s+Connectivity[^\S\r\n]*\r?$", re.I | re.M)
RESTRICTED_DIAGNOSTICS = {"Services", "SysVolCheck", "Replications", "NetLogons"}
AVAILABILITY_REASONS = {
    "dns_unresolved": "Nome não resolvido no DNS; consultas não executadas",
    "controller_unreachable": "Sem resposta a partir do Rigel; consultas não executadas",
    "adws_unavailable": "Porta ADWS 9389 inacessível; falhas e fila não consultadas",
    "probe_timeout": "Verificação de disponibilidade excedeu o limite; consultas não executadas",
    "probe_failed": "Verificação de disponibilidade inconclusiva; consultas não executadas",
}


def _diagnostic_statuses(controller):
    diagnostic = controller.get("dcdiag") or {}
    value = diagnostic.get("value") or {}
    tests = {test["name"]: test for test in value.get("test_results", [])}
    # Older collector versions stored Connectivity only in the tool output.
    if "Connectivity" not in tests:
        match = CONNECTIVITY_RESULT.search(value.get("output", ""))
        if match:
            tests["Connectivity"] = {"state": match[1].lower()}
    return {
        name: tests.get(name, {"state": diagnostic.get("state"), "reason": diagnostic.get("reason")})
        for name in ("Connectivity", "Advertising")
    }


def observed_time(value):
    try:
        timestamp = datetime.fromisoformat(value)
        return timestamp if timestamp.utcoffset() is not None else None
    except (TypeError, ValueError):
        return None


def _valid_observations(record, **fields):
    for key, value_type in fields.items():
        item = record.get(key)
        if not isinstance(item, dict) or item.get("state") not in {"collected", "inconclusive"}:
            return False
        if item["state"] == "collected" and value_type is not None and not isinstance(item.get("value"), value_type):
            return False
    return True


def read_report(path):
    try:
        with path.open("rb") as stream:
            payload = stream.read(MAX_REPORT_BYTES + 1)
        if len(payload) > MAX_REPORT_BYTES:
            return None
        report = json.loads(payload)
        if type(report["version"]) is not int or report["version"] != 1:
            return None
        attempt = report["attempt"]
        if attempt["state"] not in ATTEMPT_STATES or not observed_time(attempt["started_at"]):
            return None
        if not observed_time(attempt["deadline_at"]):
            return None
        snapshot = report["snapshot"]
        if snapshot is not None:
            if "summary" in snapshot and not _valid_observations(snapshot, summary=dict):
                return None
            stale_after = snapshot["stale_after_minutes"]
            if (not observed_time(snapshot["finished_at"]) or type(stale_after) is not int or
                    not 1 <= stale_after <= 1440 or snapshot["outcome"] not in {"partial", "completed"}):
                return None
            for field in ("domains", "controllers"):
                records = snapshot[field]
                if not isinstance(records, list) or not all(isinstance(record, dict) for record in records):
                    return None
            for dc in snapshot["controllers"]:
                if not _valid_observations(dc, failures=list, queue=int, infrastructure=dict):
                    return None
            for domain in snapshot["domains"]:
                if not _valid_observations(domain, inventory=None, roles=dict):
                    return None
        return report
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None


def load_replication_details():
    report = read_report(STATE_DIR / "report.json")
    if report is None:
        return None
    now = datetime.now(timezone.utc)
    attempt = report["attempt"]
    if attempt["state"] == "running" and now > observed_time(attempt["deadline_at"]):
        attempt.update(state="failed", reason="interrupted")
    snapshot = report["snapshot"]
    report["operational_errors"] = []
    if snapshot is not None:
        for controller in snapshot["controllers"]:
            incomplete = [controller[field] for field in ("failures", "queue")
                          if controller[field]["state"] != "collected"
                          and controller[field].get("reason") != "access_denied"]
            if incomplete:
                name = controller["host"].split(".")[0].capitalize()
                message = next((AVAILABILITY_REASONS[item["reason"]] for item in incomplete
                                if item.get("reason") in AVAILABILITY_REASONS), None)
                if message is None:
                    message = "Tempo limite na consulta de replicação" if any(item.get("reason") == "timeout" for item in incomplete) else "Consulta de replicação inconclusiva"
                report["operational_errors"].append(f"{name} · {message}")
            controller["diagnostic_statuses"] = _diagnostic_statuses(controller)
            diagnostic = controller.get("dcdiag") or {}
            native = diagnostic.get("value") or {}
            tests = native.get("test_results", [])
            visible = []
            for test in tests:
                if test["name"] in RESTRICTED_DIAGNOSTICS or test.get("reason") == "access_denied":
                    continue
                item = dict(test)
                section = re.search(r"Starting test:\s*" + re.escape(item["name"]) +
                                    r"\b(.*?)(?=Starting test:|\Z)", native.get("output", ""), re.S | re.I)
                if section:
                    lines = [line.strip() for line in section[1].splitlines()
                             if line.strip() and "omitted by user request" not in line]
                    item["evidence"] = "\n".join(lines)[:12000]
                    if item["state"] != "passed":
                        item["message"] = " ".join(lines)[:700]
                visible.append(item)
                if item["name"] in controller["diagnostic_statuses"]:
                    controller["diagnostic_statuses"][item["name"]] = item
            controller["visible_diagnostic_tests"] = visible
    report["stale"] = snapshot is not None and (
        now - observed_time(snapshot["finished_at"]) > timedelta(minutes=snapshot["stale_after_minutes"])
    )
    return report
