"""Grava acessos no cofre do Sentinel sem argumentos de senha ou eco no terminal."""
import argparse
from getpass import getpass
from core.secret_store import SecretStoreError
from .service_account import ACCOUNT_PATTERN
from .ad_vault import ad_secret_store, review_secret_store, save_review_credentials


def credential_dialog(system):
    import tkinter as tk
    from tkinter import ttk

    window = tk.Tk()
    window.title('Sentinel - ' + system.upper())
    window.resizable(False, False)
    frame = ttk.Frame(window, padding=16)
    frame.grid()
    label = 'Usuario (DOMINIO\\conta)' if system == 'ad' else 'Usuario'
    ttk.Label(frame, text=label).grid(row=0, column=0, sticky='w')
    username = ttk.Entry(frame, width=44)
    username.grid(row=1, column=0, columnspan=2, pady=(4, 12), sticky='ew')
    ttk.Label(frame, text='Senha').grid(row=2, column=0, sticky='w')
    password = ttk.Entry(frame, width=34, show='*')
    password.grid(row=3, column=0, pady=4, sticky='ew')
    status = ttk.Label(frame, text='')
    status.grid(row=4, column=0, columnspan=2, sticky='w', pady=8)
    result = None

    def paste():
        try:
            value = window.clipboard_get()
        except tk.TclError:
            status.configure(text='Nao foi possivel colar. Confira a area de transferencia.')
            return
        password.delete(0, tk.END)
        password.insert(0, value)
        password.focus_set()

    def submit(event=None):
        nonlocal result
        user, secret = username.get().strip(), password.get()
        if not user or not secret:
            status.configure(text='Preencha usuario e senha.')
            return
        if system == 'ad' and not ACCOUNT_PATTERN.fullmatch(user):
            status.configure(text='Use DOMINIO\\conta, sem espacos.')
            return
        result = (user, secret)
        window.quit()

    ttk.Button(frame, text='Colar', command=paste).grid(row=3, column=1, padx=(8, 0))
    ttk.Button(frame, text='Cancelar', command=window.quit).grid(row=5, column=0, sticky='w')
    ttk.Button(frame, text='Cadastrar / atualizar', command=submit).grid(row=5, column=1)
    window.bind('<Return>', submit)
    window.protocol('WM_DELETE_WINDOW', window.quit)
    username.focus_set()
    try:
        window.mainloop()
        return result
    finally:
        password.delete(0, tk.END)
        window.destroy()


def main(argv=None):
    parser = argparse.ArgumentParser(description='Configurar acesso da Revisao de Acessos no cofre do Sentinel.')
    parser.add_argument('sistema', choices=('ad', 'zabbix', 'grafana', 'admanager', 'fortianalyzer', 'fortimanager'))
    parser.add_argument('--gui', action='store_true', help='Abre janela com senha mascarada e botao Colar.')
    parser.add_argument('--skip-legacy-import', action='store_true',
                        help='Nova identidade sem acesso ao cofre antigo: cadastra apenas o sistema informado no cofre proprio.')
    args = parser.parse_args(argv)
    if args.gui:
        try:
            credentials = credential_dialog(args.sistema)
        except Exception:
            parser.exit(1, 'Nao foi possivel abrir a janela. Nenhuma credencial foi gravada.\n')
        if credentials is None:
            print('Cadastro cancelado. Nenhuma credencial foi gravada.')
            return
        username, password = credentials
    else:
        username = getpass('Usuario (entrada oculta): ').strip()
        password = getpass('Senha (entrada oculta): ')
    if not username or not password:
        parser.error('Usuario e senha nao podem ficar vazios.')
    if args.sistema == 'ad' and not ACCOUNT_PATTERN.fullmatch(username):
        parser.error('Informe a conta tecnica no formato DOMINIO\\conta, com caracteres ASCII usuais.')
    try:
        store = ad_secret_store() if args.sistema == 'ad' else review_secret_store()
        values = {f'access-review/{args.sistema}/username': username,
                  f'access-review/{args.sistema}/password': password}
        if args.sistema == 'ad':
            store.put_many(values)
            if store.get_many(values) != values:
                raise SecretStoreError('Leitura de confirmacao divergente.')
        else:
            save_review_credentials(values, store=store, import_legacy=not args.skip_legacy_import)
    except (SecretStoreError, OSError):
        parser.exit(1, 'Nao foi possivel atualizar o cofre do Sentinel.\n')
    print('Acesso salvo e leitura confirmada no cofre para a conta Windows atual.')


if __name__ == '__main__':
    main()
