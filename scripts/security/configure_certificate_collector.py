"""Cadastre a credencial do coletor de certificados no cofre Windows do Sentinel."""

import argparse
from getpass import GetPassWarning, getpass
from pathlib import Path
import sys
import warnings


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coleta_dados_acraby import PASSWORD_REFERENCE, USERNAME_REFERENCE, load_credentials
from core.secret_store import JsonSecretStore, SecretStoreError


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Verifica a leitura sem exibir a credencial.")
    mode.add_argument("--replace-existing", action="store_true", help="Substitui a credencial já cadastrada.")
    args = parser.parse_args(argv)

    try:
        if args.check:
            load_credentials()
            print("Credencial de certificados disponível para esta conta Windows.")
            return 0

        store = JsonSecretStore()
        exists = store.contains(USERNAME_REFERENCE) or store.contains(PASSWORD_REFERENCE)
        if exists and not args.replace_existing:
            print("Já existe um cadastro. Use --replace-existing para substituí-lo.", file=sys.stderr)
            return 1
        if args.replace_existing and not exists:
            print("Ainda não existe um cadastro. Execute sem --replace-existing.", file=sys.stderr)
            return 1

        username = input("Usuário de coleta (DOMÍNIO\\usuário ou usuário@domínio): ").strip()
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            password = getpass("Senha da conta de coleta: ")
        if not username or not password.strip():
            print("Informe um usuário e uma senha válidos.", file=sys.stderr)
            return 1

        secrets = {USERNAME_REFERENCE: username, PASSWORD_REFERENCE: password}
        store.put_many(secrets)
        if store.get_many(secrets) != secrets:
            raise SecretStoreError("Leitura de confirmação divergente.")
        print("Usuário e senha cadastrados e verificados no cofre do Sentinel.")
        return 0
    except (EOFError, GetPassWarning, KeyboardInterrupt):
        print("Cadastro interrompido. Para cadastrar, use um terminal interativo.", file=sys.stderr)
    except (OSError, SecretStoreError, ValueError):
        print("Não foi possível ler ou gravar a credencial no cofre desta conta Windows.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
