"""Register or verify an executor's private SQL credential; never runs jobs."""

import argparse
from getpass import getpass
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def verify_account(expected):
    from scripts.database.postgresql_backup import runtime_guard
    runtime_guard()
    if ROOT != Path(r'C:\Automacao'):
        raise ValueError('Use a instalacao C:\\Automacao.')
    account = subprocess.run([str(Path(os.environ['SystemRoot'])/'System32/whoami.exe')],
        check=True, capture_output=True, text=True).stdout.strip()
    if not expected or account.casefold() != expected.casefold():
        raise ValueError('Conta Windows divergente.')


def check(connect, read_password, progress):
    from services.operational_postgres import _identity
    progress['stage'] = 'credencial_sql_dpapi'
    password = read_password()
    try:
        if not isinstance(password, str) or not password:
            raise ValueError()
        progress['stage'] = 'conexao_sql'
        with connect(host='127.0.0.1', port=5433, dbname='sentinel', user='sentinel_collector',
                     password=password, connect_timeout=5,
                     application_name='sentinel_executor_sql_check',
                     options='-c search_path=pg_catalog -c default_transaction_read_only=on') as connection:
            with connection.cursor() as cursor:
                cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                cursor.execute("SET LOCAL statement_timeout='5s'")
                _identity(cursor)
                progress['stage'] = 'historico_sql_somente_leitura'
                cursor.execute('SELECT version FROM operacional.access_review_history_runtime WHERE id=1')
                if cursor.fetchone() != (1,):
                    raise ValueError()
                cursor.execute('SELECT id FROM operacional.access_review_jobs LIMIT 1')
                cursor.fetchone()
    finally:
        password = None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--register', action='store_true')
    mode.add_argument('--check', action='store_true')
    parser.add_argument('--expected-account', required=True)
    parser.add_argument('--replace-existing', action='store_true')
    args = parser.parse_args(argv)
    if args.replace_existing and not args.register:
        parser.error('--replace-existing exige --register')
    progress = {'stage': 'conta_windows'}
    report = {'conta_windows_confere': False, 'cofre_backend_modificado': False,
              'gravacoes_sql_executadas': False, 'jobs_executados': False,
              'backend_alterado': False, 'segredos_exportados': False}
    try:
        verify_account(args.expected_account)
        report['conta_windows_confere'] = True
        progress['stage'] = 'driver_sql'
        import psycopg
        from services.operational_postgres_credentials import identity_store, read_collector_password
        if args.register:
            from scripts.database.configure_collector_secret import configure
            progress['stage'] = 'cofre_sql_da_conta'
            store = identity_store()
            if not store.path.parent.is_dir():
                raise ValueError('Prepare a pasta privada antes do cadastro.')
            progress['stage'] = 'console_interativo'
            if not sys.stdin.isatty():
                raise ValueError('Cadastro exige console interativo com entrada oculta.')
            progress['stage'] = 'cadastro_sql_dpapi'
            password = getpass('Senha SQL de sentinel_collector (nao e senha Windows nem sentinel_admin): ')
            try:
                if not password:
                    raise ValueError('Senha vazia.')
                configure(password, store=store, connect=psycopg.connect,
                          replace_existing=args.replace_existing)
            finally:
                password = None
            report['cofre_sql_da_conta_gravado'] = True
        check(psycopg.connect, read_collector_password, progress)
        report.update(operacao_confirmada=True, conexao_e_historico_sql_confirmados=True)
        print(json.dumps(report, ensure_ascii=True))
        return 0
    except (Exception, KeyboardInterrupt):
        report.update(operacao_confirmada=False, etapa=progress['stage'])
        print(json.dumps(report, ensure_ascii=True))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
