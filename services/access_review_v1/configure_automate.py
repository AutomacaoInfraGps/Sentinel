"""Cadastro interativo de acesso ao Automate na identidade Windows do backend."""
import argparse
from getpass import getpass, GetPassWarning
import warnings
from core.secret_store import JsonSecretStore
from .automate import validate_endpoint, SIGNED_URL_REFERENCE, probe_signed_endpoint
from .windows_sessions import SessionError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('oauth', 'sas', 'test-sas'), nargs='?', default='oauth')
    args = parser.parse_args()
    if args.mode == 'test-sas':
        try:
            probe_signed_endpoint()
        except SessionError as exc:
            parser.exit(1, f'[{exc.code}] {exc}\n')
        print('TESTE_HTTP_OK: chamada pelo cofre concluída. Nenhuma coleta local foi iniciada.')
        return
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', GetPassWarning)
            secret = getpass('URL assinada (entrada oculta): ' if args.mode == 'sas' else 'Segredo da aplicação Entra (entrada oculta): ')
    except (GetPassWarning, EOFError):
        parser.exit(1, 'Entrada oculta indisponível. Execute em um terminal interativo.\n')
    if not secret:
        parser.error('Acesso não informado.')
    if args.mode == 'sas':
        try:
            validate_endpoint(secret, signed=True)
        except SessionError:
            parser.exit(1, '[AUTOMATE_URL_INVALID] A URL não corresponde ao formato HTTPS assinado esperado para o gatilho. Nenhum acesso foi gravado.\n')
    try:
        reference = SIGNED_URL_REFERENCE if args.mode == 'sas' else 'access-review/automate/client-secret'
        JsonSecretStore().put_many({reference: secret})
    except Exception as exc:
        denied = isinstance(exc, PermissionError) or isinstance(exc.__cause__, PermissionError)
        code = 'VAULT_ACCESS_DENIED' if denied else 'AUTOMATE_VAULT_WRITE_FAILED'
        parser.exit(1, f'[{code}] A validação do acesso passou, mas não foi possível gravar no cofre. '
                      f'Tipo: {type(exc).__name__}; WinError: {getattr(exc, "winerror", None)}.\n')
    print('Acesso do Power Automate salvo no cofre da conta Windows atual.')


if __name__ == '__main__':
    main()
