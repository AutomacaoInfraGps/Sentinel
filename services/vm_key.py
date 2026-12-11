"""Portable VM encryption; only the DPAPI-wrapped key is kept on the host."""

import base64
import json
from pathlib import Path
import re

from cryptography.fernet import Fernet

KEY_PATH = Path(__file__).resolve().parents[1] / 'instance/vm-key/key.json'
MECHANISM = 'fernet-recoverable-v1'
PROOF = 'Sentinel/VM/recovery-check/v1'


class VMKeyError(RuntimeError):
    def __init__(self):
        super().__init__('Chave de VMs indisponivel ou recuperacao nao confirmada.')


class PortableProtector:
    mechanism = MECHANISM

    def __init__(self, key_hex):
        try:
            if not isinstance(key_hex, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', key_hex):
                raise ValueError()
            self._fernet = Fernet(base64.urlsafe_b64encode(bytes.fromhex(key_hex)))
        except Exception:
            raise VMKeyError() from None

    def protect(self, text):
        try:
            return self._fernet.encrypt(text.encode('utf-8'))
        except Exception:
            raise VMKeyError() from None

    def unprotect(self, blob):
        try:
            return self._fernet.decrypt(bytes(blob)).decode('utf-8')
        except Exception:
            raise VMKeyError() from None


def _validate(bundle):
    if (not isinstance(bundle, dict) or set(bundle) != {'version', 'mechanism', 'wrapped_key', 'recovery_check'}
            or type(bundle['version']) is not int or bundle['version'] != 1 or bundle['mechanism'] != MECHANISM
            or any(not isinstance(bundle[key], str) or not bundle[key] or len(bundle[key]) > 32768
                   for key in ('wrapped_key', 'recovery_check'))):
        raise VMKeyError()
    return bundle


def prepare_bundle(key_hex, wrapper):
    try:
        codec = PortableProtector(key_hex)
        wrapped = bytes(wrapper.protect(json.dumps({'scope': 'vm-key-v1', 'key': key_hex})))
        bundle = {'version': 1, 'mechanism': MECHANISM,
                  'wrapped_key': base64.b64encode(wrapped).decode('ascii'),
                  'recovery_check': codec.protect(PROOF).decode('ascii')}
        if from_bundle(bundle, wrapper).unprotect(codec.protect('roundtrip')) != 'roundtrip':
            raise VMKeyError()
        return bundle
    except Exception:
        raise VMKeyError() from None


def recovery_codec(bundle, key_hex):
    try:
        _validate(bundle)
        codec = PortableProtector(key_hex)
        if codec.unprotect(bundle['recovery_check'].encode('ascii')) != PROOF:
            raise VMKeyError()
        return codec
    except Exception:
        raise VMKeyError() from None


def from_bundle(bundle, wrapper):
    try:
        _validate(bundle)
        decoded = json.loads(wrapper.unprotect(base64.b64decode(bundle['wrapped_key'], validate=True)))
        if not isinstance(decoded, dict) or set(decoded) != {'scope', 'key'} or decoded['scope'] != 'vm-key-v1':
            raise VMKeyError()
        return recovery_codec(bundle, decoded['key'])
    except Exception:
        raise VMKeyError() from None


def read_bundle(path=None):
    try:
        path = KEY_PATH if path is None else path
        if path.stat().st_size > 65536:
            raise VMKeyError()
        return _validate(json.loads(path.read_text(encoding='utf-8')))
    except Exception:
        raise VMKeyError() from None


def runtime_protector():
    from core.secret_store import DpapiCurrentUserProtector
    return from_bundle(read_bundle(), DpapiCurrentUserProtector())
