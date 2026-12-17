"""Sentinel-only logical backup and isolated restore test. No production writes or retention deletes."""

import argparse
from datetime import datetime, timezone
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BACKUP_ROOT = Path(r'E:\Sentinel\PostgreSQL\backups\automatico')
BIN = Path(r'C:\Program Files\PostgreSQL\18\bin')
NAME = re.compile(r'sentinel-[0-9]{8}T[0-9]{12}Z')
RESTORE_NAME = re.compile(r'sentinel_restorecheck_[0-9]{8}_[0-9]{12}')
RESTORE_STAGES = frozenset({'entrada_senha', 'conexao_admin', 'identidade_admin', 'conferencia_destino',
    'criacao_banco_isolado', 'restricao_acesso', 'pg_restore', 'conexao_restaurada',
    'conferencia_tabelas', 'comparacao_snapshot', 'recibo'})
ERROR_TYPES = frozenset({'BackupError', 'OperationalError', 'InterfaceError', 'ProgrammingError',
    'InsufficientPrivilege', 'InvalidCatalogName', 'InvalidPassword', 'InvalidAuthorizationSpecification',
    'UnicodeDecodeError', 'TimeoutExpired', 'ConnectionTimeout', 'FileNotFoundError',
    'PermissionError', 'OSError', 'ValueError', 'ModuleNotFoundError'})
PRIVATE_SCHEMAS = "n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname !~ '^pg_toast' AND n.nspname !~ '^pg_temp'"


class BackupError(RuntimeError):
    pass


def runtime_guard():
    if (os.name != 'nt' or os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        raise BackupError('ambiente_divergente')
    if any(key.upper().startswith('PG') for key in os.environ):
        raise BackupError('ambiente_libpq_externo_nao_permitido')


def child_environment(password, *, read_only):
    # No inherited libpq routing, service file, passfile or arbitrary PGOPTIONS.
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith('PG')}
    env.update(PGPASSWORD=password, PGCONNECT_TIMEOUT='5',
               PGOPTIONS='-c search_path=pg_catalog -c timezone=UTC' +
                         (' -c default_transaction_read_only=on' if read_only else ''))
    return env


def invoke_pg(tool, args, *, password=None, read_only=True):
    if tool not in ('pg_dump.exe', 'pg_restore.exe'):
        raise BackupError('ferramenta_invalida')
    env = child_environment(password, read_only=read_only) if password is not None else child_environment('', read_only=True)
    try:
        result = subprocess.run([str(BIN / tool), *args], env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=1200, check=False)
        if result.returncode != 0:
            raise BackupError('ferramenta_postgresql_falhou')
    finally:
        env.clear()


def connection_args(user, database):
    return ['--host=127.0.0.1', '--port=5433', '--username=' + user, '--no-password', '--dbname=' + database]


def assert_backup_directory():
    runtime_guard()
    for directory in [*reversed(BACKUP_ROOT.parents), BACKUP_ROOT]:
        info = directory.stat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise BackupError('pasta_redirecionada_ou_invalida')
    # Check the effective folder policy before writing sensitive dump data.
    policy = r"""
$ErrorActionPreference='Stop'
$a=Get-Acl -LiteralPath 'E:\Sentinel\PostgreSQL\backups\automatico'
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$allowed=@($sid,'S-1-5-18','S-1-5-32-544')
$bad=@($a.Access | Where-Object {
  $_.AccessControlType -eq 'Allow' -and
  $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value -notin $allowed
})
if (-not $a.AreAccessRulesProtected -or $bad.Count -gt 0) { exit 1 }
"""
    checked = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', policy],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, timeout=30, check=False)
    if checked.returncode != 0:
        raise BackupError('acl_backup_nao_confirmada')


def identity(cursor, *, database, user, admin=False):
    cursor.execute('SELECT current_database(),current_user,inet_server_port(),'
                   "(SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname='sentinel')")
    if cursor.fetchone() != (database, user, 5433, 'sentinel_owner'):
        raise BackupError('instancia_divergente')
    if admin:
        cursor.execute("SELECT replace(current_setting('data_directory'),chr(92),'/')")
        if cursor.fetchone() != ('E:/Sentinel/PostgreSQL/data',):
            raise BackupError('diretorio_dados_divergente')


def begin_read(cursor):
    cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
    cursor.execute("SET LOCAL statement_timeout='30s'")
    cursor.execute("SET LOCAL lock_timeout='2s'")
    cursor.execute("SET LOCAL timezone='UTC'")
    cursor.execute("SET LOCAL datestyle='ISO, YMD'")
    cursor.execute("SET LOCAL intervalstyle='iso_8601'")
    cursor.execute("SET LOCAL bytea_output='hex'")
    cursor.execute('SET LOCAL extra_float_digits=3')


def privileges(cursor):
    cursor.execute("SELECT c.relkind, count(*), count(*) FILTER (WHERE NOT "
                   "CASE WHEN c.relkind='S' THEN has_sequence_privilege(c.oid,'SELECT') "
                   "ELSE has_table_privilege(c.oid,'SELECT') END), "
                   "count(*) FILTER (WHERE c.relrowsecurity) "
                   'FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace '
                   'WHERE ' + PRIVATE_SCHEMAS + " AND c.relkind IN ('r','p','S','f','m') GROUP BY c.relkind")
    rows = cursor.fetchall()
    report = {'tabelas': sum(row[1] for row in rows if row[0] in ('r', 'p')),
              'sequencias': sum(row[1] for row in rows if row[0] == 'S'),
              'tabelas_sem_select': sum(row[2] for row in rows if row[0] in ('r', 'p')),
              'sequencias_sem_select': sum(row[2] for row in rows if row[0] == 'S'),
              'objetos_sem_select': sum(row[2] for row in rows),
              'tabelas_com_rls': sum(row[3] for row in rows),
              'objetos_nao_suportados': sum(row[1] for row in rows if row[0] in ('f', 'm'))}
    cursor.execute('SELECT count(*) FROM pg_largeobject_metadata')
    report['large_objects'] = cursor.fetchone()[0]
    report['backup_com_credencial_existente_permitido'] = (
        report['tabelas'] > 0 and not any(report[key] for key in (
            'objetos_sem_select', 'tabelas_com_rls', 'objetos_nao_suportados', 'large_objects')))
    return report


def preflight():
    runtime_guard()
    from services.operational_postgres import connect_collector
    with connect_collector(read_only=True) as connection:
        with connection.cursor() as cursor:
            begin_read(cursor)
            identity(cursor, database='sentinel', user='sentinel_collector')
            report = privileges(cursor)
    return {'modo': 'preflight_backup_somente_leitura', **report,
            'permissoes_alteradas': False, 'gravacoes_executadas': False}


def table_fingerprints(cursor):
    from psycopg import sql
    cursor.execute('SELECT n.nspname,c.relname FROM pg_class c '
                   'JOIN pg_namespace n ON n.oid=c.relnamespace WHERE ' + PRIVATE_SCHEMAS +
                   " AND c.relkind IN ('r','p') ORDER BY n.nspname COLLATE \"C\",c.relname COLLATE \"C\"")
    tables = cursor.fetchall()
    fingerprints = []
    for schema, table in tables:
        cursor.execute(sql.SQL('SELECT to_jsonb(t)::text FROM {}.{} AS t').format(
            sql.Identifier(schema), sql.Identifier(table)))
        hashes = sorted(hashlib.sha256(row[0].encode('utf-8')).digest() for row in cursor)
        fingerprints.append({'schema': schema, 'table': table, 'rows': len(hashes),
                             'sha256': hashlib.sha256(b''.join(hashes)).hexdigest()})
    return fingerprints


def file_hash(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_json(path, payload):
    temporary = path.with_name(path.name + '.partial-' + uuid.uuid4().hex)
    with temporary.open('x', encoding='utf-8') as stream:
        json.dump(payload, stream, ensure_ascii=True, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def backup():
    assert_backup_directory()
    if shutil.disk_usage(BACKUP_ROOT).free < 5 * 1024**3:
        raise BackupError('espaco_livre_abaixo_5_gib')
    from core.secret_store import _InterprocessFileLock, JsonSecretStore
    from services.operational_postgres import connect_collector, SECRET_REFERENCE
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    stem = 'sentinel-' + stamp
    partial = BACKUP_ROOT / (stem + '.dump.partial')
    dump = BACKUP_ROOT / (stem + '.dump')
    manifest = BACKUP_ROOT / (stem + '.json')
    with _InterprocessFileLock(BACKUP_ROOT / 'backup.lock', timeout=0.25):
        if partial.exists() or dump.exists() or manifest.exists():
            raise BackupError('arquivo_ja_existe')
        with connect_collector(read_only=True) as connection:
            with connection.cursor() as cursor:
                begin_read(cursor)
                identity(cursor, database='sentinel', user='sentinel_collector')
                if not privileges(cursor)['backup_com_credencial_existente_permitido']:
                    raise BackupError('permissoes_de_leitura_insuficientes')
                cursor.execute("SELECT pg_database_size('sentinel')")
                if shutil.disk_usage(BACKUP_ROOT).free < 2 * cursor.fetchone()[0] + 5 * 1024**3:
                    raise BackupError('espaco_insuficiente_para_backup_com_reserva')
                cursor.execute('SELECT pg_export_snapshot()')
                snapshot = cursor.fetchone()[0]
                fingerprints = table_fingerprints(cursor)
                password = JsonSecretStore().get(SECRET_REFERENCE)
                try:
                    invoke_pg('pg_dump.exe', [*connection_args('sentinel_collector', 'sentinel'),
                        '--format=custom', '--lock-wait-timeout=5s', '--snapshot=' + snapshot,
                        '--file=' + str(partial)], password=password)
                finally:
                    password = None
        if not partial.is_file() or partial.stat().st_size == 0:
            raise BackupError('dump_vazio')
        invoke_pg('pg_restore.exe', ['--list', str(partial)])
        payload = {'version': 1, 'database': 'sentinel', 'captured_at_utc': stamp,
                   'dump_sha256': file_hash(partial), 'tables': fingerprints,
                   'sequence_values_in_snapshot': False, 'global_roles_included': False}
        partial.rename(dump)
        atomic_json(manifest, payload)
        result = {'backup_confirmado': True, 'arquivo': dump.name, 'tabelas': len(fingerprints),
                  'bytes': dump.stat().st_size, 'restauracao_testada': False,
                  'arquivos_antigos_removidos': False, 'producao_alterada': False}
        atomic_json(BACKUP_ROOT / 'ultimo-backup.json', result)
    return result


def load_manifest(path):
    # Only our own completed daily backup pairs, never arbitrary paths or old rehearsal dumps.
    if path.parent != BACKUP_ROOT or path.suffix != '.json' or not NAME.fullmatch(path.stem):
        raise BackupError('manifesto_fora_do_escopo')
    dump = path.with_suffix('.dump')
    for item in (path, dump):
        info = item.stat()
        if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise BackupError('arquivo_redirecionado')
    payload = json.loads(path.read_text(encoding='utf-8'))
    if (payload.get('version') != 1 or payload.get('database') != 'sentinel'
            or not isinstance(payload.get('tables'), list) or not payload['tables']
            or file_hash(dump) != payload.get('dump_sha256')):
        raise BackupError('integridade_backup_nao_confirmada')
    return dump, payload


def check_restore_receipt(path):
    """Validate the completed local restore receipt, without another restore or SQL connection."""
    assert_backup_directory()
    _, manifest = load_manifest(path)
    receipt_path = path.with_suffix('.restauracao.json')
    info = receipt_path.stat()
    if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise BackupError('recibo_redirecionado')
    receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
    target = receipt.get('banco_isolado')
    if (receipt.get('restauracao_isolada_confirmada') is not True
            or receipt.get('dados_conferem_com_snapshot_backup') is not True
            or type(receipt.get('tabelas_conferidas')) is not int
            or receipt['tabelas_conferidas'] != len(manifest['tables'])
            or not isinstance(target, str) or not RESTORE_NAME.fullmatch(target)
            or ('dump_sha256' in receipt and receipt['dump_sha256'] != manifest['dump_sha256'])):
        raise BackupError('recibo_restauracao_nao_confirmado')
    # Older receipts are bound by their unique filename in the protected folder.
    return {'recibo_restauracao_validado': True, 'restauracao_isolada_confirmada': True,
            'banco_isolado': target, 'tabelas_conferidas': receipt['tabelas_conferidas'],
            'dump_integridade_confirmada': True, 'nova_restauracao_executada': False,
            'postgresql_acessado': False}


def admin_password(*, gui=False):
    if not gui:
        return getpass.getpass('Senha SQL de sentinel_admin (somente teste isolado): ')
    import tkinter as tk
    from tkinter import simpledialog
    root = tk.Tk()
    try:
        root.withdraw()
        root.attributes('-topmost', True)
        password = simpledialog.askstring('Restauracao isolada do Sentinel',
            'Senha SQL de sentinel_admin (Ctrl+V para colar):', show='*', parent=root)
        if password is None or not password:
            raise BackupError('entrada_senha_cancelada')
        return password
    finally:
        root.destroy()


def test_restore(path, *, gui=False):
    assert_backup_directory()
    dump, manifest = load_manifest(path)
    import psycopg
    from psycopg import sql
    target = 'sentinel_restorecheck_' + datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S%f')
    if not RESTORE_NAME.fullmatch(target):
        raise BackupError('nome_banco_invalido')
    created = False
    create_attempted = False
    password = None
    phase = 'entrada_senha'
    try:
        password = admin_password(gui=gui)
        phase = 'conexao_admin'
        # Use the same database where the operator's psql admin connection already worked.
        with psycopg.connect(host='127.0.0.1', port=5433, dbname='sentinel', user='sentinel_admin',
                             password=password, connect_timeout=5, autocommit=True) as admin:
            with admin.cursor() as cursor:
                phase = 'identidade_admin'
                identity(cursor, database='sentinel', user='sentinel_admin', admin=True)
                phase = 'conferencia_destino'
                cursor.execute('SELECT 1 FROM pg_database WHERE datname=%s', (target,))
                if cursor.fetchone() is not None:
                    raise BackupError('destino_ja_existe')
                phase = 'criacao_banco_isolado'
                create_attempted = True
                cursor.execute(sql.SQL('CREATE DATABASE {} WITH TEMPLATE template0 OWNER sentinel_admin').format(sql.Identifier(target)))
                created = True
                phase = 'restricao_acesso'
                cursor.execute(sql.SQL('REVOKE ALL ON DATABASE {} FROM PUBLIC').format(sql.Identifier(target)))
        phase = 'pg_restore'
        invoke_pg('pg_restore.exe', [*connection_args('sentinel_admin', target), '--exit-on-error',
                  '--single-transaction', str(dump)], password=password, read_only=False)
        phase = 'conexao_restaurada'
        with psycopg.connect(host='127.0.0.1', port=5433, dbname=target, user='sentinel_admin',
                             password=password, connect_timeout=5,
                             options='-c default_transaction_read_only=on -c search_path=pg_catalog') as restored:
            with restored.cursor() as cursor:
                begin_read(cursor)
                identity(cursor, database=target, user='sentinel_admin', admin=True)
                phase = 'conferencia_tabelas'
                actual = table_fingerprints(cursor)
        phase = 'comparacao_snapshot'
        if actual != manifest['tables']:
            raise BackupError('dados_restaurados_divergentes')
        result = {'restauracao_isolada_confirmada': True, 'banco_isolado': target,
                  'tabelas_conferidas': len(actual), 'dados_conferem_com_snapshot_backup': True,
                  'producao_alterada': False, 'banco_isolado_mantido': True,
                  'roles_globais_restauradas': False, 'dpapi_recuperado_em_outra_conta': False}
        phase = 'recibo'
        atomic_json(path.with_suffix('.restauracao.json'), {**result, 'dump_sha256': manifest['dump_sha256']})
        return result
    except Exception as error:
        error.restore_stage = phase
        if create_attempted:
            error.reserved_database = target
        if created:
            error.isolated_database = target
        raise
    finally:
        password = None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--preflight', action='store_true')
    action.add_argument('--backup', action='store_true')
    action.add_argument('--test-restore', type=Path)
    action.add_argument('--check-restore-receipt', type=Path)
    parser.add_argument('--password-gui', action='store_true', help='Janela com suporte a colar a senha SQL.')
    args = parser.parse_args(argv)
    if args.password_gui and not args.test_restore:
        parser.error('--password-gui exige --test-restore.')
    stage = ('conferencia_recibo' if args.check_restore_receipt else
             'preflight' if args.preflight else 'backup' if args.backup else 'restauracao_isolada')
    try:
        runtime_guard()
        if args.check_restore_receipt:
            result = check_restore_receipt(args.check_restore_receipt)
        else:
            result = preflight() if args.preflight else backup() if args.backup else test_restore(
                args.test_restore, gui=args.password_gui)
        print(json.dumps(result, ensure_ascii=True))
        return 0 if not args.preflight or result['backup_com_credencial_existente_permitido'] else 1
    except Exception as error:
        report = {'operacao_confirmada': False, 'etapa': stage,
                  'codigo': str(error) if isinstance(error, BackupError) else 'indisponivel',
                  'orientacao': 'Envie somente este retorno. Nao restaure sobre sentinel nem exclua arquivos.'}
        phase = getattr(error, 'restore_stage', None)
        if isinstance(phase, str) and phase in RESTORE_STAGES:
            report['subetapa'] = phase
        kind = type(error).__name__
        report['tipo'] = kind if kind in ERROR_TYPES else 'erro_nao_classificado'
        sqlstate = getattr(error, 'sqlstate', None)
        report['sqlstate'] = sqlstate if isinstance(sqlstate, str) and re.fullmatch('[0-9A-Z]{5}', sqlstate) else None
        reserved = getattr(error, 'reserved_database', None)
        if isinstance(reserved, str) and RESTORE_NAME.fullmatch(reserved):
            report['banco_isolado_reservado'] = reserved
        target = getattr(error, 'isolated_database', None)
        if isinstance(target, str) and RESTORE_NAME.fullmatch(target):
            report['banco_isolado_mantido'] = target
        print(json.dumps(report))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
