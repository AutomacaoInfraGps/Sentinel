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


class SetupError(vm_key.VMKeyError):
    MESSAGES = {
        'terminal_necessario': 'Use um terminal interativo; entrada redirecionada nao e aceita.',
        'confirmacao_divergente': 'A chave e a confirmacao recebidas sao diferentes.',
        'formato_invalido': 'Use exatamente 64 caracteres de 0 a 9 e de a a f, sem espacos.',
        'entrada_cancelada': 'Entrada cancelada; nenhuma chave foi instalada.',
        'entrada_longa': 'Entrada acima do limite; nenhuma chave foi instalada.',
        'colagem_indisponivel': 'Nao foi possivel ler a colagem solicitada por Ctrl+V.',
        'pasta_existente': 'A pasta protegida ja existe. Nao apagar; conferir antes de repetir.',
        'arquivo_existente': 'O arquivo protegido ja existe. Nenhuma substituicao permitida.',
        'sid_indisponivel': 'Nao foi possivel identificar a conta Windows para restringir a pasta.',
        'acl_nao_confirmada': 'As permissoes da pasta nao foram confirmadas. Nao apagar ou repetir.',
    }

    def __init__(self, code):
        self.code = code
        RuntimeError.__init__(self, self.MESSAGES[code])


def _clipboard_text():
    try:
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                                 '[Console]::Out.Write([string](Get-Clipboard -Raw))'],
                                capture_output=True, text=True, timeout=5)
        if result.returncode or len(result.stdout) > 128:
            raise ValueError()
        return result.stdout
    except Exception:
        raise SetupError('colagem_indisponivel') from None


def masked_input(prompt, read_char, paste, write):
    """Read Windows console events; never echo input or place it in command arguments."""
    write(prompt)
    characters = []
    while True:
        character = read_char()
        if character in ('\r', '\n'):
            write('\n')
            return ''.join(characters)
        if character in ('', '\x03', '\x04', '\x1b'):
            raise SetupError('entrada_cancelada')
        if character in ('\x00', '\xe0'):
            read_char()
            continue
        if character in ('\b', '\x7f'):
            if characters:
                characters.pop()
                write('\b \b')
            continue
        incoming = paste() if character == '\x16' else character if character.isprintable() else ''
        if len(characters) + len(incoming) > 128:
            raise SetupError('entrada_longa')
        characters.extend(incoming)
        write('*' * len(incoming))


def _prompt(prompt):
    if os.name == 'nt':
        import msvcrt
        def write(text):
            sys.stderr.write(text)
            sys.stderr.flush()
        return masked_input(prompt, msvcrt.getwch, _clipboard_text, write)
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        return getpass.getpass(prompt)


def read_key():
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise SetupError('terminal_necessario')
    value = _prompt('Chave do cofre (64 hex; asteriscos; Ctrl+V para colar): ')
    if not re.fullmatch(r'[0-9a-fA-F]{64}', value):
        raise SetupError('formato_invalido')
    confirmation = _prompt('Confirme a chave (asteriscos; Ctrl+V para colar): ')
    if value != confirmation:
        raise SetupError('confirmacao_divergente')
    vm_key.PortableProtector(value)
    return value


def private_directory(path):
    if os.name != 'nt':
        raise vm_key.VMKeyError()
    path.resolve().relative_to(ROOT.resolve())
    try:
        path.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        raise SetupError('pasta_existente') from None
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                             '[Security.Principal.WindowsIdentity]::GetCurrent().User.Value'],
                            capture_output=True, text=True, timeout=10)
    sid = result.stdout.strip()
    if result.returncode or not re.fullmatch(r'S-1-\d+(?:-\d+)+', sid):
        raise SetupError('sid_indisponivel')
    result = subprocess.run(['icacls.exe', str(path), '/inheritance:r', '/grant:r',
                             '*' + sid + ':(OI)(CI)F', '*S-1-5-18:(OI)(CI)F',
                             '*S-1-5-32-544:(OI)(CI)F'], capture_output=True, timeout=10)
    if result.returncode:
        raise SetupError('acl_nao_confirmada')


def install(bundle):
    path = vm_key.KEY_PATH
    if path.exists():
        raise SetupError('arquivo_existente')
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
    mode.add_argument('--validate-input', action='store_true', help='Masked input check only; no DPAPI, SQL or files.')
    parser.add_argument('--bundle', type=Path, help='Encrypted key bundle from backup; recovery modes only.')
    args = parser.parse_args(argv)
    stage = 'validacao_modo'
    try:
        if args.bundle and not (args.check_recovery or args.recover_new_profile):
            raise vm_key.VMKeyError()
        if args.initialize and vm_storage.enabled():
            raise vm_key.VMKeyError()
        if args.validate_input:
            stage = 'entrada_chave'
            read_key()
            operation = 'formato_e_confirmacao_validos'
        elif args.status:
            stage = 'leitura_chave_local'
            vm_key.runtime_protector()
            operation = 'chave_local_confirmada'
        else:
            if (args.initialize or args.recover_new_profile) and vm_key.KEY_PATH.exists():
                raise SetupError('arquivo_existente')
            if args.recover_new_profile and args.bundle is None:
                raise vm_key.VMKeyError()
            stage = 'leitura_bundle'
            bundle = None if args.initialize else vm_key.read_bundle(args.bundle)
            stage = 'entrada_chave'
            key = read_key()
            if bundle is not None:
                stage = 'conferencia_recuperacao'
                vm_key.recovery_codec(bundle, key)
            if args.check_recovery:
                operation = 'chave_do_cofre_confere_sem_dpapi'
            else:
                from core.secret_store import DpapiCurrentUserProtector
                stage = 'protecao_dpapi_e_fernet'
                bundle = vm_key.prepare_bundle(key, DpapiCurrentUserProtector())
                stage = 'instalacao_arquivo_protegido'
                install(bundle)
                operation = 'chave_protegida_instalada'
            del key
        print(json.dumps({'modo': operation, 'chave_exportada': False, 'postgresql_acessado': False,
                          'credenciais_vm_acessadas': False, 'backend_alterado': False}))
        return 0
    except (Exception, KeyboardInterrupt) as error:
        print(json.dumps({'modo': 'chave_nao_confirmada',
                          'etapa': stage,
                          'codigo': error.code if isinstance(error, SetupError) else 'falha_na_etapa',
                          'erro': str(error) if isinstance(error, SetupError) else
                          'Etapa nao confirmada. Nao apague nem substitua uma chave existente.'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
