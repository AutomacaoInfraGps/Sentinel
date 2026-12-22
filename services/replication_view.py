"""Read-only presentation of existing AD summaries, without inferred identities."""


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _count(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def build_replication_view(data, report=None):
    snapshot = (report or {}).get("snapshot")
    unified = bool(snapshot and "summary" in snapshot)
    if unified:
        data = snapshot["summary"].get("value", {})
    data = data if isinstance(data, dict) else {}
    controllers = snapshot.get("controllers", []) if snapshot else []
    full_names = {dc["host"].lower(): dc["host"] for dc in controllers}
    shorts = {}
    for key, value in full_names.items():
        shorts.setdefault(key.split('.')[0], []).append(value)

    def canonical(name):
        key = name.lower().rstrip('.')
        if key in full_names:
            return full_names[key]
        matches = shorts.get(key, []) if '.' not in key else []
        return matches[0] if len(matches) == 1 else name
    details = data.get("detalhes")
    details = details if isinstance(details, dict) else {}
    native = isinstance(data.get("servidores"), list)
    source = data.get("servidores") if native else details.get("controladores")
    rows = []
    invalid = 0
    for entry in source if isinstance(source, list) else []:
        if not isinstance(entry, dict):
            invalid += 1
            continue
        failures = _count(entry.get("falhas") if native else entry.get("erros"))
        total = _count(entry.get("parceiros")) if native else None
        if not native:
            parts = _text(entry.get("sucesso_total")).split("/")
            total = _count(parts[1]) if len(parts) == 2 else None
        declared = _text(entry.get("status"))
        state = "unknown"
        if failures is not None and failures > 0:
            state = "problem"
        elif failures == 0 and total is not None and total > 0:
            state = "ok"
        if declared in ("Warning", "Error"):
            state = "problem"
        section = _text(entry.get("tipo"))
        rows.append({"name": canonical(_text(entry.get("nome"))),
                     "section": section if section in ("Origem", "Destino") else "Não informada",
                     "state": state, "failures": failures, "total": total,
                     "delta": _text(entry.get("delta") if native else entry.get("latencia")),
                     "detail": _text(entry.get("detalhes"))})
    errors = data.get("erros_operacionais") if native else details.get("erros_operacionais")
    errors = [error for error in errors if isinstance(error, str)] if isinstance(errors, list) else []
    present = {row["name"].lower() for row in rows}
    if unified:
        for dc in controllers:
            if dc["host"].lower() not in present:
                rows.append({"name": dc["host"], "section": "Destino" if dc.get("read_only") is True else
                             ("Origem" if dc.get("read_only") is False else "Não informada"),
                             "state": "unknown", "failures": None, "total": None, "delta": "", "detail": "Sem resumo nesta coleta"})
    identities = {}
    for row in rows:
        if row["name"]:
            identities.setdefault(row["name"].lower(), []).append(row["state"])
    return {"rows": rows, "errors": errors, "timestamp": _text(data.get("timestamp")),
            **({"unified": True} if unified else {}),
            "controllers": len(identities), "invalid": invalid,
            "ok": sum(all(state == "ok" for state in states) for states in identities.values()),
            "problem": sum("problem" in states for states in identities.values()),
            "unknown": sum("problem" not in states and "unknown" in states for states in identities.values())}
