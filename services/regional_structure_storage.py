"""Opt-in regional authority and per-writer state. No automatic migration or fallback."""

from copy import deepcopy
from dataclasses import dataclass
import json
import os
from pathlib import Path
from uuid import uuid4

from core.environment_loader import is_credential_reference, resolve_credential_references
from services.regional_structure_repository import (
    RegionalStructureError, RegionalStructureRepository, SECRET_FIELDS, validate_structure,
)


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'instance/regional-structure-storage.json'
REQUIRED_PATH = ROOT / 'instance/regional-structure-sql-only.json'
SOURCE_PATH = ROOT / 'estrutura_regionais.json'


def enabled():
    try:
        required = REQUIRED_PATH.exists()
        if required:
            guard = json.loads(REQUIRED_PATH.read_text(encoding='utf-8-sig'))
            if (not isinstance(guard, dict) or set(guard) != {'version'}
                    or type(guard['version']) is not int or guard['version'] != 1):
                raise RegionalStructureError()
        try:
            config = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'))
        except FileNotFoundError:
            if required:
                raise RegionalStructureError() from None
            return False
        if not isinstance(config, dict) or config != {'backend': 'postgresql'} or not required:
            raise RegionalStructureError()
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise RegionalStructureError()
    except (OSError, ValueError):
        raise RegionalStructureError() from None
    return True


def require_canonical_source(path):
    if Path(path).resolve() != SOURCE_PATH.resolve():
        raise RegionalStructureError('dados_invalidos')


def source_available(path):
    if enabled():
        require_canonical_source(path)
        return True
    return Path(path).exists()


def read_structure(path):
    """Metadata/catalog read only; credentials remain references, never resolved here."""
    if enabled():
        return _read_sql_structure(path)
    return json.loads(Path(path).read_text(encoding='utf-8'))


def _read_sql_structure(path):
    require_canonical_source(path)
    return validate_structure(RegionalStructureRepository().read().payload)


def read_publication_structure(path):
    """Keep the publishers' strict legacy parser; SQL metadata never resolves secrets."""
    if enabled():
        return _read_sql_structure(path)
    from scripts.database.import_switch_catalog import _load
    return _load(Path(path).read_bytes())


def http_error(error):
    from flask import jsonify
    status = {'conflito': 409, 'dados_invalidos': 400}.get(error.code, 503)
    return jsonify({'success': False, 'code': error.code,
                    'message': 'Operacao regional SQL nao confirmada. Confira o estado antes de repetir.'}), status


@dataclass(frozen=True, repr=False)
class RegionalSourceCapture:
    content: bytes
    backend: str
    revision: int | None

    def provenance(self):
        if self.backend != 'postgresql':
            return {}
        return {'origem_catalogo_regional': 'postgresql',
                'base_hash_catalogo_regional': 'projecao_sql_versionada',
                'revisao_catalogo_regional': self.revision}


def _capture_regional_source(path, sql):
    if not sql:
        return RegionalSourceCapture(Path(path).read_bytes(), 'json', None)
    require_canonical_source(path)
    snapshot = RegionalStructureRepository().read()
    payload = validate_structure(snapshot.payload)
    # These consumers need identities/metadata, never servers, links or secret references.
    fields = ('nome', 'descricao', 'estado', 'uf')
    projection = {'origem_cadastro': {'backend': 'postgresql', 'revisao': snapshot.revision},
                  'regionais': {code: {key: entry[key] for key in fields if key in entry}
                                for code, entry in payload['regionais'].items()},
                  'configuracao': {key: value for key, value in payload.get('configuracao', {}).items()
                                   if key == 'ultima_atualizacao'}}
    raw = json.dumps(projection, sort_keys=True, ensure_ascii=True, allow_nan=False,
                     separators=(',', ':')).encode('utf-8')
    return RegionalSourceCapture(raw, 'postgresql', snapshot.revision)


def capture_regional_source(path):
    return _capture_regional_source(path, enabled())


def regional_source_unchanged(path, capture):
    sql = enabled()
    if sql != (capture.backend == 'postgresql'):
        raise RegionalStructureError('conflito')
    return _capture_regional_source(path, sql) == capture


def capture_connectivity_source(path):
    if not enabled():
        return RegionalSourceCapture(Path(path).read_bytes(), 'json', None)
    require_canonical_source(path)
    snapshot = RegionalStructureRepository().read()
    payload = validate_structure(snapshot.payload)
    projection = {'origem_cadastro': {'backend': 'postgresql', 'revisao': snapshot.revision},
                  'regionais': {code: {'servidores': [
                      {key: server[key] for key in ('id', 'ip', 'ativo') if key in server}
                      for server in entry.get('servidores', [])]}
                      for code, entry in payload['regionais'].items()}}
    raw = json.dumps(projection, sort_keys=True, ensure_ascii=True, allow_nan=False,
                     separators=(',', ':')).encode('utf-8')
    return RegionalSourceCapture(raw, 'postgresql', snapshot.revision)


def connectivity_source_unchanged(path, capture):
    if enabled() != (capture.backend == 'postgresql'):
        raise RegionalStructureError('conflito')
    return capture_connectivity_source(path) == capture


def _references(value):
    if is_credential_reference(value):
        yield value['credential_ref']
    elif isinstance(value, dict):
        for item in value.values():
            yield from _references(item)
    elif isinstance(value, list):
        for item in value:
            yield from _references(item)


def _read_secrets(store, references):
    references = tuple(sorted(set(references)))
    if not references:
        return {}
    get_many = getattr(store, 'get_many', None)
    secrets = (get_many(references) if callable(get_many)
               else {ref: store.get(ref) for ref in references})
    if (not isinstance(secrets, dict) or set(secrets) != set(references)
            or any(not isinstance(value, str) or not value for value in secrets.values())):
        raise RegionalStructureError()
    return secrets


class RegionalStructureSession:
    """One thread's aggregate/revision; vault entries are immutable from this writer."""
    def __init__(self, *, store_factory, repository=None):
        self._repo = repository or RegionalStructureRepository()
        self._store_factory = store_factory
        self._revision = None
        self._raw = None
        self._secrets = {}
        self.payload = None
        self._loaded = False

    def current(self):
        if not self._loaded:
            return self.load()
        if self._revision is None:
            raise RegionalStructureError('conflito')
        return self.payload

    def load(self):
        self._loaded = True
        self._revision = None
        self.payload = None
        self._raw, self._secrets = None, {}
        try:
            snapshot = self._repo.read()
            raw = validate_structure(snapshot.payload)
            references = set(_references(raw))
            store = self._store_factory() if references else None
            secrets = _read_secrets(store, references)
            payload = resolve_credential_references(raw, secret_store=store, resolved_secrets=secrets)
        except RegionalStructureError:
            raise
        except Exception:
            raise RegionalStructureError() from None
        self._raw, self._secrets = raw, secrets
        self._revision = snapshot.revision
        self.payload = payload
        return payload

    def _prepare(self, value, old, pending, depth=0):
        if depth > 32:
            raise RegionalStructureError('dados_invalidos')
        if is_credential_reference(value):
            return deepcopy(value)
        if is_credential_reference(old):
            ref = old['credential_ref']
            if value == self._secrets.get(ref):
                return deepcopy(old)
            return self._new_reference(value, pending)
        if isinstance(value, dict):
            previous = old if isinstance(old, dict) else {}
            result = {}
            for key, item in value.items():
                if (isinstance(key, str) and key.casefold() in SECRET_FIELDS
                        and item is not None and item != '' and not is_credential_reference(item)):
                    prior = previous.get(key)
                    result[key] = (deepcopy(prior) if is_credential_reference(prior)
                                   and item == self._secrets.get(prior['credential_ref'])
                                   else self._new_reference(item, pending))
                else:
                    result[key] = self._prepare(item, previous.get(key), pending, depth + 1)
            return result
        if isinstance(value, list):
            previous = old if isinstance(old, list) else []
            return [self._prepare(item, previous[index] if index < len(previous) else None,
                                  pending, depth + 1) for index, item in enumerate(value)]
        return value

    @staticmethod
    def _new_reference(value, pending):
        if value is None or value == '':
            return value
        if not isinstance(value, str) or '\x00' in value or len(value) > 65536:
            raise RegionalStructureError('dados_invalidos')
        reference = 'regionals/runtime/secret-' + uuid4().hex
        pending[reference] = value
        return {'credential_ref': reference}

    def save(self):
        if self._revision is None:
            raise RegionalStructureError('conflito')
        revision = self._revision
        self._revision = None
        try:
            pending = {}
            payload = self._prepare(self.payload, self._raw, pending)
            payload = validate_structure(payload)
            references = set(_references(payload))
            store = self._store_factory() if references else None
            for reference, value in pending.items():
                store.put(reference, value)
            secrets = _read_secrets(store, references)
            if any(secrets[ref] != value for ref, value in pending.items()):
                raise RegionalStructureError()
            snapshot = self._repo.save(payload, expected_revision=revision)
        except RegionalStructureError:
            raise
        except Exception:
            raise RegionalStructureError() from None
        self._raw, self._secrets = deepcopy(snapshot.payload), secrets
        self._revision = snapshot.revision
        self.payload = resolve_credential_references(self._raw, secret_store=store,
                                                     resolved_secrets=secrets)
        return self.payload
