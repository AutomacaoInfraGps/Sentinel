"""Cadastro interativo de acesso ao Automate na identidade Windows do backend."""
import argparse
from getpass import getpass, GetPassWarning
import warnings
from core.secret_store import JsonSecretStore, SecretStoreError
from .automate import validate_endpoint, SIGNED_URL_REFERENCE, probe_signed_endpoint
from .windows_sessions import SessionError


def secret_dialog(mode):
    import tkinter as tk
    from tkinter import ttk

    window = tk.Tk()
    window.title('Sentinel - Power Automate')
    window.resizable(False, False)
    frame = ttk.Frame(window, padding=16)
    frame.grid()
    ttk.Label(frame, text='URL assinada' if mode == 'sas' else 'Segredo da aplicacao Entra').grid(
        row=0, column=0, sticky='w')
    entry = ttk.Entry(frame, width=64, show='*')
    entry.grid(row=1, column=0, columnspan=2, pady=8)
    status = ttk.Label(frame, text='')
    status.grid(row=2, column=0, columnspan=2, sticky='w', pady=8)
    result = None

    def paste():
        try:
            value = window.clipboard_get()
        except tk.TclError:
            status.configure(text='Nao foi possivel colar. Confira a area de transferencia.')
            return
        entry.delete(0, tk.END)
        entry.insert(0, value)
        entry.focus_set()

    def submit(event=None):
        nonlocal result
        value = entry.get()
        if not value:
            status.configure(text='Preencha o acesso.')
            return
        if mode == 'sas':
            try:
                validate_endpoint(value, signed=True)
            except SessionError:
                status.configure(text='URL invalida. Cole somente a URL HTTPS, sem espacos ou Markdown.')
                return
        result = value
        window.quit()

    ttk.Button(frame, text='Colar', command=paste).grid(row=3, column=0, sticky='w')
    ttk.Button(frame, text='Cadastrar / atualizar', command=submit).grid(row=3, column=1, sticky='e')
    ttk.Button(frame, text='Cancelar', command=window.quit).grid(row=4, column=0, sticky='w', pady=8)
    window.bind('<Return>', submit)
    window.protocol('WM_DELETE_WINDOW', window.quit)
    entry.focus_set()
    try:
        window.mainloop()
        return result
    finally:
        entry.delete(0, tk.END)
        window.destroy()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('oauth', 'sas', 'test-sas'), nargs='?', default='oauth')
    parser.add_argument('--gui', action='store_true', help='Abre campo mascarado com botao Colar.')
    args = parser.parse_args(argv)
    if args.mode == 'test-sas' and args.gui:
        parser.error('--gui e somente para cadastro; nao executa teste HTTP.')
    if args.mode == 'test-sas':
        try:
            probe_signed_endpoint()
        except SessionError as exc:
            parser.exit(1, f'[{exc.code}] {exc}\n')
        print('TESTE_HTTP_OK: chamada pelo cofre concluída. Nenhuma coleta local foi iniciada.')
        return
    if args.gui:
        try:
            secret = secret_dialog(args.mode)
        except Exception:
            parser.exit(1, 'Janela indisponivel. Nenhum acesso foi gravado.\n')
        if secret is None:
            print('Cadastro cancelado. Nenhum acesso foi gravado.')
            return
    else:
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
        store = JsonSecretStore()
        values = {reference: secret}
        store.put_many(values)
        if store.get_many(values) != values:
            raise SecretStoreError('Leitura de confirmacao divergente.')
    except Exception as exc:
        denied = isinstance(exc, PermissionError) or isinstance(exc.__cause__, PermissionError)
        code = 'VAULT_ACCESS_DENIED' if denied else 'AUTOMATE_VAULT_WRITE_FAILED'
        parser.exit(1, f'[{code}] A validação do acesso passou, mas não foi possível gravar no cofre. '
                      f'Tipo: {type(exc).__name__}; WinError: {getattr(exc, "winerror", None)}.\n')
    print('Acesso do Power Automate salvo no cofre da conta Windows atual.')


if __name__ == '__main__':
    main()
