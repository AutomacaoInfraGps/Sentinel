"""Opt-in native firmware boundary; no SQLite, jobs or equipment fallback."""
from copy import deepcopy
import json
import os
from pathlib import Path

from services.switch_firmware_inventory_repository import FirmwareInventoryError, FirmwareInventoryRepository
from scripts.database.audit_switch_firmware_sources import COLUMNS

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/switch-firmware-inventory-storage.json'
REQUIRED_PATH = ROOT / 'instance/switch-firmware-inventory-sql-only.json'


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise FirmwareInventoryError('dados_invalidos')
        result[key] = value
    return result


def enabled():
    try:
        required = REQUIRED_PATH.exists()
        if required:
            guard = json.loads(REQUIRED_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
            if not isinstance(guard, dict) or set(guard) != {'version'} or type(guard['version']) is not int or guard['version'] != 1:
                raise FirmwareInventoryError()
        try:
            config = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
        except FileNotFoundError:
            if required:
                raise FirmwareInventoryError() from None
            return False
        if config != {'backend': 'postgresql'} or not required:
            raise FirmwareInventoryError()
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise FirmwareInventoryError()
    except (OSError, ValueError, RecursionError):
        raise FirmwareInventoryError() from None
    return True


def read():
    if not enabled():
        raise FirmwareInventoryError('conflito')
    from flask import g, has_app_context
    key = '_sentinel_firmware_primary_inventory'
    value = getattr(g, key, None) if has_app_context() else None
    if value is None:
        value = FirmwareInventoryRepository().read()
        if has_app_context():
            setattr(g, key, value)
    return deepcopy(value)


def get(host):
    matches = [row for row in read().payload if row['host'] == host]
    return deepcopy(matches[0]) if len(matches) == 1 else None


def record(incoming):
    if not enabled():
        raise FirmwareInventoryError('conflito')
    result = FirmwareInventoryRepository().record_identity(incoming)
    from flask import g, has_app_context
    if has_app_context():
        g.pop('_sentinel_firmware_primary_inventory', None)
    matches = [row for row in result.payload if row['host'] == incoming['host']]
    if len(matches) != 1:
        raise FirmwareInventoryError('conflito')
    return deepcopy(matches[0])


def project(records):
    snapshot = read()
    native = {row['host']: row for row in snapshot.payload}
    result = deepcopy(records)
    for row in result:
        expected = native.get(row.get('host'))
        if expected is None or any(row.get(key) != expected[key] for key in COLUMNS):
            raise FirmwareInventoryError('conflito')
    return result
