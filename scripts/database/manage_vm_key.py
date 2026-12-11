"""Interactive VM key provisioning/recovery. Never accepts a key in argv or environment."""

import argparse
import getpass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import warnings

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import vm_key, vm_storage


def read_key():
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise vm_key.VMKeyError()
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        value = getpass.getpass('Chave do cofre (64 caracteres hexadecimais, entrada oculta): ')
        confirmation = getpass.getpass('Confirme a chave do cofre (entrada oculta): ')
    if value != confirmation:
        raise vm_key.VMKeyError()
    vm_key.PortableProtector(value)
    return value


def private_directory(path):
    if os.name != 'nt':
        raise vm_key.VMKeyError()
    path.resolve().relative_to(ROOT.resolve())
    path.mkdir(parents=True, exist_ok=False)
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                             '[Security.Principal.WindowsIdentity]::GetCurrent().User.Value'],
                            capture_output=True, text=True, timeout=10)
    sid = result.stdout.strip()
    if result.returncode or not re.fullmatch(r'S-1-\d+(?:-\d+)+', sid):
        raise vm_key.VMKeyError()
    result = subprocess.run(['icacls.exe', str(path), '/inheritance:r', '/grant:r',
                             '*' + sid + ':(OI)(CI)F', '*S-1-5-18:(OI)(CI)F',
                             '*S-1-5-32-544:(OI)(CI)F'], capture_output=True, timeout=10)
    if result.returncode:
        raise vm_key.VMKeyError()


def install(bundle):
    path = vm_key.KEY_PATH
    if path.exists():
        raise vm_key.VMKeyError()
    private_directory(path.parent)
    # Exclusive creation: concurrent provisioning must never replace an existing key.
    with path.open('x', encoding='utf-8') as stream:
        json.dump(bundle, stream, ensure_ascii=True)
        stream.flush()
        os.fsync(stream.fileno())
    if vm_key.read_bundle(path) != bundle:
        raise vm_key.VMKeyError()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--initialize', action='store_true')
    mode.add_argument('--check-recovery', action='store_true')
    mode.add_argument('--recover-new-profile', action='store_true')
    mode.add_argument('--status', action='store_true')
    parser.add_argument('--bundle', type=Path, help='Encrypted key bundle from backup; recovery modes only.')
    args = parser.parse_args(argv)
    try:
        if args.bundle and not (args.check_recovery or args.recover_new_profile):
            raise vm_key.VMKeyError()
        if args.initialize and vm_storage.enabled():
            raise vm_key.VMKeyError()
        if args.status:
            vm_key.runtime_protector()
            operation = 'chave_local_confirmada'
        else:
            if (args.initialize or args.recover_new_profile) and vm_key.KEY_PATH.exists():
                raise vm_key.VMKeyError()
            if args.recover_new_profile and args.bundle is None:
                raise vm_key.VMKeyError()
            bundle = None if args.initialize else vm_key.read_bundle(args.bundle)
            key = read_key()
            if bundle is not None:
                vm_key.recovery_codec(bundle, key)
            if args.check_recovery:
                operation = 'chave_do_cofre_confere_sem_dpapi'
            else:
                from core.secret_store import DpapiCurrentUserProtector
                install(vm_key.prepare_bundle(key, DpapiCurrentUserProtector()))
                operation = 'chave_protegida_instalada'
            del key
        print(json.dumps({'modo': operation, 'chave_exportada': False, 'postgresql_acessado': False,
                          'credenciais_vm_acessadas': False, 'backend_alterado': False}))
        return 0
    except Exception:
        print(json.dumps({'modo': 'chave_nao_confirmada',
                          'erro': 'Confira modo, chave no cofre, perfil Windows e arquivo protegido. Nao apague nem substitua uma chave existente.'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
