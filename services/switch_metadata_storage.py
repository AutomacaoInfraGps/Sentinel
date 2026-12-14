"""Opt-in SQL metadata boundary. No initialization, migration or local fallback."""

import json
import os
from pathlib import Path

from services.switch_metadata_repository import SwitchMetadataError, SwitchMetadataRepository

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/switch-metadata-storage.json'
REQUIRED_PATH = ROOT / 'instance/switch-metadata-sql-only.json'
SOURCE_PATH = ROOT / 'output/switches_metadata.json'
DISPLAY_FIELDS = ('modelo', 'modelo_source', 'local', 'is_core', 'core_source')


def enabled():
    try:
        required = REQUIRED_PATH.exists()
        if required:
            guard = json.loads(REQUIRED_PATH.read_text(encoding='utf-8-sig'))
            if (not isinstance(guard, dict) or set(guard) != {'version'}
                    or type(guard['version']) is not int or guard['version'] != 1):
                raise SwitchMetadataError()
        try:
            config = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'))
        except FileNotFoundError:
            if required:
                raise SwitchMetadataError() from None
            return False
        if not isinstance(config, dict) or config != {'backend': 'postgresql'} or not required:
            raise SwitchMetadataError()
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise SwitchMetadataError()
    except (OSError, ValueError):
        raise SwitchMetadataError() from None
    return True


class MetadataDocument(dict):
    def __init__(self, snapshot):
        super().__init__(snapshot.payload)
        self.revision = snapshot.revision
        self.consumed = False

    def __repr__(self):
        return '<SQL switch metadata document>'


def _canonical(path):
    if Path(path).resolve() != SOURCE_PATH.resolve():
        raise SwitchMetadataError('dados_invalidos')


def read(path):
    _canonical(path)
    return MetadataDocument(SwitchMetadataRepository().read())


def save(path, document):
    _canonical(path)
    if not isinstance(document, MetadataDocument) or document.consumed:
        raise SwitchMetadataError('conflito')
    document.consumed = True
    if not enabled():
        raise SwitchMetadataError('conflito')
    result = SwitchMetadataRepository().save(dict(document), expected_revision=document.revision)
    from flask import g, has_request_context
    if has_request_context():
        g.pop('_switch_metadata_sql_document', None)
    return result


def _display_document():
    from flask import g, has_request_context
    if not has_request_context():
        return read(SOURCE_PATH)
    name = '_switch_metadata_sql_document'
    if not hasattr(g, name):
        setattr(g, name, read(SOURCE_PATH))
    return getattr(g, name)


def project(records):
    """Overlay metadata only; one SQL snapshot per request, no cross-request cache."""
    items = [dict(item) for item in records]
    if not enabled() or not items:
        return items
    document = _display_document()
    for item in items:
        hostid = str(item.get('hostid') or '').strip()
        host = str(item.get('host') or '').strip().casefold()
        key = 'hostid:' + hostid if hostid else 'host:' + host if host else ''
        record = document.get(key) or document.get('host:' + host, {})
        for field in ('modelo', 'local'):
            value = str(record.get(field) or '').strip()
            if value:
                item[field] = value
        if str(record.get('modelo') or '').strip():
            item['modelo_source'] = str(record.get('modelo_source') or 'manual').strip().casefold()
        item['is_core'] = record.get('is_core', False)
        item['core_source'] = 'manual' if 'is_core' in record else None
    return items
