import json
import os
import tempfile
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from threading import Lock

from config import PROJECT_ROOT


STATE_FILE = PROJECT_ROOT / "output" / "sentinel_operational_state.json"
DEVICE_GROUPS = ("servidores", "switches", "links", "aps", "vpns", "firewalls", "admins")
_lock = Lock()
_VOLATILE_FIELDS = {
    "ultima_verificacao",
    "ultima_atualizacao_mapa",
    "updated_at",
    "changed_at",
}


def _now_iso():
    return datetime.now().isoformat()


def _device_key(device):
    for field in ("hostid", "id", "ip", "nome", "host", "tunel"):
        value = str((device or {}).get(field) or "").strip().lower()
        if value:
            return f"{field}:{value}"
    return ""


def _device_signature(device):
    return {
        key: value
        for key, value in (device or {}).items()
        if key not in _VOLATILE_FIELDS
    }


def load_operational_state(path=None):
    state_path = Path(path or STATE_FILE)
    try:
        payload = json.loads(state_path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_atomic(payload, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.stem}-",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, default=str)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    finally:
        if os.path.exists(temporary_name):
            os.unlink(temporary_name)


def _publish_vpn_shadow(records, path):
    try:
        import logging
        from services.operational_vpn_postgres import publish_vpn_records
        publish_vpn_records(records, path, logging.getLogger(__name__))
    except Exception:
        import logging
        logging.getLogger(__name__).warning(
            'PostgreSQL paralelo de VPNs indisponivel. Cache original preservado.')


def publish_map_snapshot(map_data, source="mapa", path=None, collected_at=None):
    from services import vpn_observation_storage
    state_path = Path(path or STATE_FILE)
    primary_vpns = vpn_observation_storage.selected(state_path)
    now = collected_at or _now_iso()
    regionals = (map_data or {}).get("regionais") or []

    with _lock:
        previous = load_operational_state(state_path)
        previous_groups = previous.get("groups") or {}
        groups = {}

        for group in DEVICE_GROUPS:
            if group == 'vpns' and primary_vpns:
                continue
            old_records = previous_groups.get(group, {}).get("records") or []
            old_by_key = {
                (str(item.get("regional") or ""), _device_key(item)): item
                for item in old_records
                if _device_key(item)
            }
            records = []
            for regional in regionals:
                regional_code = str(regional.get("codigo") or "").strip()
                for raw_device in regional.get(group) or []:
                    device = deepcopy(raw_device)
                    device["regional"] = regional_code
                    key = (regional_code, _device_key(device))
                    old = old_by_key.get(key)
                    changed = old is None or _device_signature(old) != _device_signature(device)
                    device["updated_at"] = now
                    device["changed_at"] = now if changed else old.get("changed_at") or now
                    records.append(device)

            for raw_device in ((map_data or {}).get("unmapped") or {}).get(group) or []:
                device = deepcopy(raw_device)
                regional_code = str(device.get("regional") or "SEM_REGIONAL").strip()
                device["regional"] = regional_code
                key = (regional_code, _device_key(device))
                old = old_by_key.get(key)
                changed = old is None or _device_signature(old) != _device_signature(device)
                device["updated_at"] = now
                device["changed_at"] = now if changed else old.get("changed_at") or now
                records.append(device)

            groups[group] = {
                "source": source,
                "updated_at": now,
                "records": records,
            }

        payload = {
            "version": 1,
            "updated_at": now,
            "source": source,
            "groups": groups,
            "regionals": deepcopy(regionals),
            "summary": deepcopy((map_data or {}).get("resumo") or {}),
        }
        _write_atomic(payload, state_path)
    if not primary_vpns:
        _publish_vpn_shadow(groups['vpns']['records'], state_path)
    return payload


def publish_group_records(group, records, source="manual", path=None, collected_at=None, publication=None):
    if group not in DEVICE_GROUPS:
        raise ValueError(f"Grupo operacional invalido: {group}")

    state_path = Path(path or STATE_FILE)
    from services import vpn_observation_storage
    primary_vpns = vpn_observation_storage.selected(state_path)
    if group == 'vpns' and (primary_vpns or publication is not None):
        return vpn_observation_storage.publish_records(records, source=source,
            publication=publication, collected_at=collected_at)
    now = collected_at or _now_iso()
    with _lock:
        state = load_operational_state(state_path)
        groups = state.setdefault("groups", {})
        if primary_vpns:
            groups.pop('vpns', None)
        old_records = (groups.get(group) or {}).get("records") or []
        old_by_key = {
            (str(item.get("regional") or ""), _device_key(item)): item
            for item in old_records
            if _device_key(item)
        }
        published = []
        for raw_record in records or []:
            record = deepcopy(raw_record)
            key = (str(record.get("regional") or ""), _device_key(record))
            old = old_by_key.get(key)
            changed = old is None or _device_signature(old) != _device_signature(record)
            record["updated_at"] = now
            record["changed_at"] = now if changed else old.get("changed_at") or now
            published.append(record)

        groups[group] = {
            "source": source,
            "updated_at": now,
            "records": published,
        }
        state.update({"version": 1, "updated_at": now, "source": source})
        _write_atomic(state, state_path)
        result = deepcopy(groups[group])
    if group == 'vpns':
        _publish_vpn_shadow(result['records'], state_path)
    return result


def records_for(group, regional=None, path=None):
    from services import vpn_observation_storage
    if group == 'vpns' and vpn_observation_storage.selected(path):
        records = vpn_observation_storage.primary_records()
    else:
        records = load_operational_state(path).get("groups", {}).get(group, {}).get("records") or []
    if regional is None:
        return deepcopy(records)
    regional_norm = str(regional or "").strip().upper()
    return [
        deepcopy(item)
        for item in records
        if str(item.get("regional") or "").strip().upper() == regional_norm
    ]
