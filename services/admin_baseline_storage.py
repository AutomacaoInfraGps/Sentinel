"""Opt-in approved baseline boundary. No migration or observed-account access."""

import json
import os
from dataclasses import dataclass
from pathlib import Path

from services.admin_baseline_repository import AdminBaselineError, AdminBaselineRepository

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/admin-baseline-storage.json'
REQUIRED_PATH = ROOT / 'instance/admin-baseline-sql-only.json'


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise AdminBaselineError('dados_invalidos')
        result[key] = value
    return result


def configured_source(root=None):
    root = ROOT if root is None else Path(root)
    try:
        raw = (root / 'environment.json').read_bytes()
        if not raw or len(raw) > 8_000_000:
            raise AdminBaselineError('dados_invalidos')
        environment = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique)
        if not isinstance(environment, dict):
            raise AdminBaselineError('dados_invalidos')
        settings = environment.get('fortianalyzer', {})
        if not isinstance(settings, dict):
            raise AdminBaselineError('dados_invalidos')
        configured = settings.get('admin_baseline_file', 'admin_baseline.json')
        if not isinstance(configured, str) or not configured.strip():
            raise AdminBaselineError('dados_invalidos')
        path = Path(configured)
        return path if path.is_absolute() else root / path
    except (OSError, ValueError, RecursionError):
        raise AdminBaselineError('dados_invalidos') from None


def enabled():
    try:
        required = REQUIRED_PATH.exists()
        if required:
            guard = json.loads(REQUIRED_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
            if (not isinstance(guard, dict) or set(guard) != {'version'}
                    or type(guard['version']) is not int or guard['version'] != 1):
                raise AdminBaselineError()
        try:
            config = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
        except FileNotFoundError:
            if required:
                raise AdminBaselineError() from None
            return False
        if not isinstance(config, dict) or config != {'backend': 'postgresql'} or not required:
            raise AdminBaselineError()
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise AdminBaselineError()
    except (OSError, ValueError):
        raise AdminBaselineError() from None
    return True


def _canonical(path):
    selected = Path(path).resolve()
    if selected != configured_source().resolve():
        raise AdminBaselineError('conflito')
    return selected


class BaselineDocument(dict):
    def __init__(self, snapshot, source):
        super().__init__(snapshot.payload)
        self.revision = snapshot.revision
        self.source = source
        self.consumed = False

    def __repr__(self):
        return '<SQL approved baseline document>'


def read(path):
    source = _canonical(path)
    return BaselineDocument(AdminBaselineRepository().read(), source)


def save(path, document):
    if not isinstance(document, BaselineDocument) or document.consumed:
        raise AdminBaselineError('conflito')
    document.consumed = True
    if not enabled() or _canonical(path) != document.source:
        raise AdminBaselineError('conflito')
    return AdminBaselineRepository().save(dict(document), expected_revision=document.revision)


@dataclass(frozen=True, repr=False)
class BaselineSource:
    content: bytes
    revision: object
    source: Path


def capture_baseline_source(path):
    path = Path(path).resolve()
    if not enabled():
        return BaselineSource(path.read_bytes(), None, path)
    document = read(path)
    from services.admin_baseline_projection import baseline_bytes
    content = baseline_bytes(dict(document))
    return BaselineSource(content, document.revision, path)


def baseline_source_unchanged(capture):
    current = capture_baseline_source(capture.source)
    return current.revision == capture.revision and current.content == capture.content
