"""Parse repadmin summaries without confusing failure counts with percentages."""

from datetime import datetime, timezone
import re


ROW = re.compile(r"^\s*(\S+)\s+(.+?)\s+(\d+)\s*/\s*(\d+)\s+(\d+)%?(?:\s+(.*))?\s*$")


def parse_summary(output, timestamp=None):
    timestamp = timestamp or datetime.now(timezone.utc).isoformat()
    rows, errors = [], []
    section = None
    for line in output.splitlines():
        if re.match(r"\s*(?:Source DSA|DSA (?:Origem|de origem))\b", line, re.I):
            section = "Origem"
            continue
        if re.match(r"\s*(?:Destination DSA|DSA (?:Destino|de destino))\b", line, re.I):
            section = "Destino"
            continue
        if re.match(r"\s*\d+\s+-\s+\S+", line):
            errors.append(line.strip())
            continue
        match = ROW.match(line) if section else None
        if not match:
            continue
        name, delta, failures, total, percent, detail = match.groups()
        failures, total = int(failures), int(total)
        rows.append({"nome": name, "tipo": section, "delta": delta, "falhas": failures,
                     "erros": failures, "parceiros": total, "replicacoes": total,
                     "status": "Error" if failures else ("OK" if total else "Unknown"),
                     "ultima_replicacao": timestamp, "detalhes": detail or ""})
    identities = {row["nome"].lower() for row in rows}
    error_names = {match[1].lower().rstrip('.') for error in errors
                   if (match := re.search(r"-\s*(\S+)", error))}
    # Errors are observations of the command, not fabricated replication failures.
    problem = {row["nome"].lower() for row in rows if row["falhas"] > 0}
    known_shorts = {name.split('.')[0] for name in identities}
    identities.update(name for name in error_names if name.split('.')[0] not in known_shorts)
    affected = {name for name in identities if any(name.split('.')[0] == error.split('.')[0] for error in error_names)}
    problem.update(affected)
    for row in rows:
        if row["nome"].lower() in affected:
            row["status"] = "Error"
    return {"timestamp": timestamp, "total_servidores": len(identities),
            "servidores_saudaveis": len({row["nome"].lower() for row in rows
                                        if row["status"] == "OK"} - problem),
            "servidores_problemas": len(problem), "servidores": rows, "erros_operacionais": errors}


def summary_observation(result):
    if result["state"] != "collected":
        return {key: result[key] for key in ("state", "reason")}
    native = result["value"]
    payload = parse_summary(native.get("output", ""))
    if not payload["servidores"] and not payload["erros_operacionais"]:
        return {"state": "inconclusive", "reason": "summary_unrecognized",
                "output": native.get("output", "")[:12000]}
    partial = native.get("exit_code") != 0 or bool(payload["erros_operacionais"])
    return {"state": "inconclusive" if partial else "collected", "value": payload,
            **({"reason": "summary_partial"} if partial else {})}
