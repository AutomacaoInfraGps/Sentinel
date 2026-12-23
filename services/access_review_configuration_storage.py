"""Explicit inactive selection and immutable configuration for an execution."""

from copy import deepcopy
import json
import os
from pathlib import Path
import stat
from uuid import UUID

from services.access_review_configuration_repository import (
    AccessReviewConfigurationRepository, ConfigurationStoreError, SOURCES,
)

ROOT = Path(__file__).resolve().parents[1]
DATA_ROOT = ROOT / 'instance/access_review'
CONFIG_PATH = ROOT / 'instance/access-review-configuration-storage.json'
REQUIRED_PATH = ROOT / 'instance/access-review-configuration-sql-only.json'


def _unique(pairs):
    result = {}
    for key,value in pairs:
        if key in result:
            raise ConfigurationStoreError('dados_invalidos')
        result[key] = value
    return result


def _guard_path(path):
    for current in (Path(path), *Path(path).parents):
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if current.is_symlink() or getattr(info,'st_file_attributes',0)&0x400:
            raise ConfigurationStoreError('dados_invalidos')


def _flag(path):
    _guard_path(path)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
        raise ConfigurationStoreError('dados_invalidos')
    with path.open('rb') as stream:
        raw = stream.read(4097)
    if len(raw)>4096:
        raise ConfigurationStoreError('dados_invalidos')
    return json.loads(raw.decode('utf-8-sig'),object_pairs_hook=_unique)


def enabled():
    try:
        if not os.path.lexists(CONFIG_PATH) and not os.path.lexists(REQUIRED_PATH):
            return False
        config,guard = _flag(CONFIG_PATH),_flag(REQUIRED_PATH)
        if (config != {'backend':'postgresql'} or not isinstance(guard,dict) or
                set(guard) != {'version'} or type(guard['version']) is not int or guard['version'] != 1 or
                os.environ.get('COMPUTERNAME','').upper() != 'RIGEL' or
                os.environ.get('SENTINEL_RUNTIME_MODE','production').strip().lower() != 'production'):
            raise ConfigurationStoreError()
        return True
    except ConfigurationStoreError:
        raise
    except (OSError,ValueError,TypeError,RecursionError):
        raise ConfigurationStoreError() from None


def _execution_scope(root):
    root = Path(root).absolute()
    _guard_path(root)
    try:
        parts = root.relative_to(DATA_ROOT.absolute()).parts
        if any(part in ('.','..') for part in parts):
            raise ConfigurationStoreError('dados_invalidos')
        if not parts:
            return None
        if len(parts)==3 and parts[:2]==('runtime','c'):
            return UUID(parts[2]).hex
        if len(parts)==4 and parts[:2]==('runtime','g') and parts[3] in ('w','l','a','f'):
            return UUID(parts[2]).hex
        if len(parts)==5 and parts[:2]==('runtime','e') and parts[3] in ('w','l','a','f') and parts[4] in ('h','home'):
            return UUID(parts[2]).hex
        if len(parts)==5 and parts[:2]==('dados','recuperacao') and parts[3] in ('windows','linux','admanager','firewalls') and parts[4] in ('h','home'):
            return UUID(parts[2]).hex
    except (ValueError,TypeError):
        pass
    raise ConfigurationStoreError('dados_invalidos')


def snapshot(root=DATA_ROOT):
    scope = _execution_scope(root)
    from services.http_read_snapshot import read_once
    source = (DATA_ROOT,CONFIG_PATH,REQUIRED_PATH,scope)
    def load():
        if not enabled():
            raise ConfigurationStoreError('conflito')
        repo = AccessReviewConfigurationRepository()
        return repo.read() if scope is None else repo.execution(scope)
    return read_once('_access_review_configuration_read',source,load)


def read_optional(root,name):
    if name not in SOURCES:
        raise ConfigurationStoreError('dados_invalidos')
    if enabled():
        return deepcopy(snapshot(root).payload[name])
    path = Path(root)/'config'/f'{name}.json'
    if not path.exists():
        return None
    value = json.loads(path.read_text(encoding='utf-8-sig'))
    if value is None:
        raise ValueError('Configuracao presente nao pode ser null.')
    return value


def read_file(path):
    path = Path(path)
    if not enabled():
        # Existing CLI callers may explicitly supply a custom filename.
        return json.loads(path.read_text(encoding='utf-8-sig'))
    if path.parent.name != 'config' or path.suffix != '.json' or path.stem not in SOURCES:
        raise ConfigurationStoreError('dados_invalidos')
    result = read_optional(path.parent.parent,path.stem)
    if result is None:
        raise FileNotFoundError()
    return result


def prepare(root,identifier,*,source_identifier=None):
    if not enabled():
        return None
    if _execution_scope(root) is not None:
        raise ConfigurationStoreError('dados_invalidos')
    return AccessReviewConfigurationRepository().execution(identifier,pin=True,source_identifier=source_identifier)


def save(payload,*,expected_revision):
    if not enabled():
        raise ConfigurationStoreError('conflito')
    from services.http_read_snapshot import invalidate
    invalidate('_access_review_configuration_read')
    try:
        return AccessReviewConfigurationRepository().save(payload,expected_revision=expected_revision)
    finally:
        invalidate('_access_review_configuration_read')


def export_execution(root,home,identifier):
    if not enabled():
        raise ConfigurationStoreError('conflito')
    if _execution_scope(root) is not None or _execution_scope(home) != UUID(str(identifier)).hex:
        raise ConfigurationStoreError('dados_invalidos')
    state = AccessReviewConfigurationRepository().execution(identifier,pin=True)
    folder = Path(home)/'config'
    folder.mkdir(parents=True,exist_ok=True)
    for name,value in state.payload.items():
        target = folder/f'{name}.json'
        _guard_path(target)
        if value is None:
            # Do not silently trust a stale export for a file absent in SQL.
            if target.exists():
                raise ConfigurationStoreError('conflito')
            continue
        raw = json.dumps(value,ensure_ascii=True,allow_nan=False,indent=2)
        if target.exists():
            if json.loads(target.read_text(encoding='utf-8-sig')) != value:
                raise ConfigurationStoreError('conflito')
        else:
            with target.open('x',encoding='utf-8') as stream:
                stream.write(raw)
    return state
