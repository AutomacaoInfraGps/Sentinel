"""Guarded Access Review cutover primitives. Default is a read-only source simulation."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
from time import monotonic

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database import postgresql_backup as recovery
from scripts.database import simulate_access_review_history as simulation
from scripts.database.rehearse_access_review_history import TABLE_COLUMNS, DDL
from services import access_review_history_repository as repository
from services import access_review_history_storage as storage

CUTOVER_ROOT = Path(r'E:\Sentinel\PostgreSQL\backups')
FOLDER = re.compile(r'access-review-cutover-[0-9]{8}_[0-9]{6}_[0-9]{3}')


def require_stopped():
    from scripts.database.migrate_vm_runtime import require_stopped_web
    require_stopped_web()
    policy = r'''
$ErrorActionPreference='Stop'
$web=Get-ScheduledTask -TaskName 'AutomacaoWebStartup' -ErrorAction Stop
if ($web.Settings.Enabled -or $web.State -eq 'Running') { exit 1 }
$pattern='services[.\\/]access_review_v1[.\\/](run_automate|run_monthly|watchdog|front_test|integrated_test)'
$active=@(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
 $_.CommandLine -and $_.CommandLine -match $pattern
})
if ($active.Count -gt 0) { exit 1 }
foreach($task in @(Get-ScheduledTask -ErrorAction Stop)) {
 foreach($action in @($task.Actions)) {
  if ($action.PSObject.Properties['Execute'] -and
      ($action.Execute+' '+$action.Arguments) -match $pattern -and
      ($task.Settings.Enabled -or $task.State -eq 'Running')) { exit 1 }
 }
}
'''
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', policy],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25, check=False)
    if result.returncode != 0:
        raise repository.AccessReviewHistoryError('fonte_ativa')


def frozen_root(path):
    path = Path(path)
    if path.parent != CUTOVER_ROOT or not FOLDER.fullmatch(path.name):
        raise repository.AccessReviewHistoryError('dados_invalidos')
    for parent in (path, *path.parents):
        info = parent.lstat()
        if (not stat.S_ISDIR(info.st_mode) or parent.is_symlink()
                or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise repository.AccessReviewHistoryError('dados_invalidos')
    policy = r'''
$ErrorActionPreference='Stop'
$a=Get-Acl -LiteralPath $env:SENTINEL_ACCESS_REVIEW_FROZEN_ROOT
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$allowed=@($sid,'S-1-5-18','S-1-5-32-544')
if (-not $a.AreAccessRulesProtected -or
 $a.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $allowed) { exit 1 }
foreach($rule in $a.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
 if ($rule.AccessControlType -eq 'Allow' -and $rule.IdentityReference.Value -notin $allowed) { exit 1 }
}
'''
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', policy],
        env=dict(os.environ, SENTINEL_ACCESS_REVIEW_FROZEN_ROOT=str(path)), stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=False)
    if result.returncode != 0:
        raise repository.AccessReviewHistoryError('dados_invalidos')
    return path


def freeze(path, *, source=simulation.source.DATA_ROOT):
    destination = frozen_root(path)
    before = simulation.read_history(source)
    for name in ('queue.sqlite3', 'executions.sqlite3'):
        # Exclusive reservation, never overwrite an earlier frozen copy.
        with (destination / name).open('xb'):
            pass
        with closing(sqlite3.connect((Path(source) / name).resolve().as_uri() + '?mode=ro', uri=True, timeout=2)) as original:
            original.execute('PRAGMA query_only=ON')
            with closing(sqlite3.connect(destination / name)) as copied:
                deadline = monotonic() + 10

                def progress(status, remaining, total):
                    if monotonic() > deadline:
                        raise repository.AccessReviewHistoryError('limite_leitura')

                original.backup(copied, pages=256, progress=progress)
    copied = simulation.read_history(destination)
    if (before.source_fingerprint != copied.source_fingerprint
            or simulation.read_history(source).source_fingerprint != copied.source_fingerprint):
        raise repository.AccessReviewHistoryError('conflito')
    return copied


def inspect_schema(cursor):
    cursor.execute('SELECT table_name,column_name FROM information_schema.columns '
                   "WHERE table_schema='operacional' AND table_name=ANY(%s)", (list(TABLE_COLUMNS),))
    found = {}
    for table, column in cursor.fetchall():
        found.setdefault(table, set()).add(column)
    cursor.execute('SELECT c.relname,c.relkind FROM pg_catalog.pg_class c '
                   'JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace '
                   "WHERE n.nspname='operacional' AND c.relname=ANY(%s)", (list(TABLE_COLUMNS),))
    physical = set(cursor.fetchall())
    if not found and not physical:
        return 'ausente'
    if found != TABLE_COLUMNS or physical != {(table, 'r') for table in TABLE_COLUMNS}:
        raise repository.AccessReviewHistoryError('conflito')
    return 'presente'


def state(repo):
    with repo._cursor() as cursor:
        schema = inspect_schema(cursor)
        if schema == 'ausente':
            return None, False, schema
        cursor.execute(repository.MARKER)
        if cursor.fetchone() is None:
            for table in TABLE_COLUMNS:
                cursor.execute('SELECT count(*) FROM operacional.' + table)
                if cursor.fetchone() != (0,):
                    raise repository.AccessReviewHistoryError('conflito')
            return None, True, schema
        return repository._read(cursor), False, schema


def check(repo, *, prepared=None):
    snapshot, empty, schema = state(repo)
    report = {'modo': 'conferencia_sql_revisao_acessos_somente_leitura',
        'postgresql_acessado': True, 'schema_sql': schema,
        'autoridade_inicializada': snapshot is not None, 'destino_vazio': empty,
        'relatorio_sql_validado': snapshot is not None, 'backend_alterado': False,
        'sqlite_lido': prepared is not None, 'jobs_executados': False}
    if snapshot is not None:
        report.update(revisao=snapshot.revision, jobs=len(snapshot.payload['jobs']),
            execucoes=len(snapshot.payload['executions']), digest_carga=repository.public_digest(snapshot.payload))
        if prepared is not None:
            if snapshot.revision != 1 or snapshot.payload != prepared.payload:
                raise repository.AccessReviewHistoryError('conflito')
            report['conteudo_integral_confere_com_copia_congelada'] = True
    return report


def apply(repo, prepared, expected_digest, *, verify_sources):
    if repository.public_digest(prepared.payload) != expected_digest:
        raise repository.AccessReviewHistoryError('conflito')
    snapshot, empty, _ = state(repo)
    if snapshot is not None or not empty:
        raise repository.AccessReviewHistoryError('conflito')
    saved = repo.initialize(prepared.payload, verify_sources=verify_sources)
    if saved.payload != prepared.payload or saved.revision != 1:
        raise repository.AccessReviewHistoryError('conflito')
    return {**prepared.summary(), 'modo': 'carga_historico_revisao_acessos_sql_confirmada',
            'postgresql_acessado': True, 'commit_executado': True, 'revisao': saved.revision,
            'backend_alterado': False}


def prepare_schema():
    import psycopg
    password = recovery.admin_password(gui=True)
    try:
        with psycopg.connect(host='127.0.0.1', port=5433, dbname='sentinel', user='sentinel_admin',
                password=password, autocommit=True, connect_timeout=5, options='-c search_path=pg_catalog') as connection:
            with connection.cursor() as cursor:
                recovery.identity(cursor, database='sentinel', user='sentinel_admin', admin=True)
                previous = inspect_schema(cursor)
                if previous == 'ausente':
                    sql = DDL.read_text(encoding='utf-8')
                    if not sql.startswith('\\set ON_ERROR_STOP on\n'):
                        raise repository.AccessReviewHistoryError('dados_invalidos')
                    cursor.execute(sql.split('\n', 1)[1], prepare=False)
                    while cursor.nextset():
                        pass
                if inspect_schema(cursor) != 'presente':
                    raise repository.AccessReviewHistoryError('conflito')
        return {'schema_sql_confirmado': True, 'schema_sql_aplicado': previous == 'ausente',
                'backend_alterado': False, 'jobs_executados': False}
    finally:
        password = None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check-database', action='store_true')
    mode.add_argument('--freeze-to', type=Path)
    mode.add_argument('--prepare-schema', action='store_true')
    mode.add_argument('--apply', action='store_true')
    mode.add_argument('--check-backup', type=Path)
    mode.add_argument('--probe-primary', action='store_true')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--verify-source', action='store_true')
    parser.add_argument('--external-writers-paused', action='store_true')
    parser.add_argument('--expected-digest')
    parser.add_argument('--backup-manifest', type=Path)
    args = parser.parse_args(argv)
    stage, commit_possible = 'ambiente', False
    try:
        recovery.runtime_guard()
        if ROOT != Path(r'C:\Automacao'):
            raise repository.AccessReviewHistoryError('conflito')
        if args.verify_source and not args.check_database:
            raise repository.AccessReviewHistoryError('dados_invalidos')
        writing = bool(args.freeze_to or args.prepare_schema or args.apply)
        if writing or args.verify_source:
            if not args.external_writers_paused:
                raise repository.AccessReviewHistoryError('fonte_ativa')
            stage = 'escritores_parados'
            require_stopped()
        if writing and storage.enabled():
            raise repository.AccessReviewHistoryError('conflito')
        if args.prepare_schema or args.apply:
            stage = 'integridade_backup'
            if args.backup_manifest is None:
                raise repository.AccessReviewHistoryError('dados_invalidos')
            recovery.assert_backup_directory()
            recovery.load_manifest(args.backup_manifest)
        if args.check_backup:
            stage = 'integridade_backup'
            recovery.assert_backup_directory()
            dump, _ = recovery.load_manifest(args.check_backup)
            report = {'backup_confirmado': True, 'arquivo': dump.name, 'backend_alterado': False}
        elif args.probe_primary:
            stage = 'selecao_sql'
            if storage.enabled() is not True:
                raise repository.AccessReviewHistoryError('conflito')
            report = check(repository.AccessReviewHistoryRepository())
            if not report['autoridade_inicializada']:
                raise repository.AccessReviewHistoryError('nao_inicializado')
            report.update(backend='postgresql_exclusivo', fallback_sqlite_permitido=False)
        elif args.check_database:
            stage = 'conferencia_sql'
            prepared = simulation.read_history(frozen_root(args.source)) if args.verify_source and args.source else None
            if args.verify_source and prepared is None:
                raise repository.AccessReviewHistoryError('dados_invalidos')
            if prepared is not None and simulation.read_history().source_fingerprint != prepared.source_fingerprint:
                raise repository.AccessReviewHistoryError('conflito')
            report = check(repository.AccessReviewHistoryRepository(), prepared=prepared)
        elif args.prepare_schema:
            stage = 'schema_052'
            report = prepare_schema()
        elif args.freeze_to:
            stage = 'copia_congelada'
            prepared = freeze(args.freeze_to)
            require_stopped()
            report = {**prepared.summary(), 'modo': 'copia_congelada_historico_revisao_acessos',
                      'copias_criadas': True, 'arquivos_origem_modificados': False}
        elif args.apply:
            stage = 'conferencia_copia_e_origem'
            if not args.source or not args.expected_digest or not re.fullmatch('[0-9a-f]{64}', args.expected_digest):
                raise repository.AccessReviewHistoryError('dados_invalidos')
            source = frozen_root(args.source)
            prepared = simulation.read_history(source)

            def verify():
                require_stopped()
                return (simulation.read_history(source).source_fingerprint == prepared.source_fingerprint
                    and simulation.read_history().source_fingerprint == prepared.source_fingerprint)

            if not verify():
                raise repository.AccessReviewHistoryError('conflito')
            stage, commit_possible = 'carga_sql', True
            report = apply(repository.AccessReviewHistoryRepository(), prepared, args.expected_digest, verify_sources=verify)
            commit_possible = False
        else:
            stage = 'simulacao_fontes'
            report = simulation.read_history().summary()
        print(json.dumps(report, indent=2, ensure_ascii=True))
        return 0
    except Exception as error:
        sqlstate = getattr(error, 'sqlstate', None)
        print(json.dumps({'modo': 'operacao_revisao_acessos_nao_confirmada', 'etapa': stage,
            'codigo': error.code if isinstance(error, repository.AccessReviewHistoryError) else 'indisponivel',
            'sqlstate': sqlstate if isinstance(sqlstate, str) and re.fullmatch('[0-9A-Z]{5}', sqlstate) else None,
            'resultado_de_commit_incerto_possivel': commit_possible, 'backend_alterado': False,
            'jobs_executados': False, 'orientacao': 'Conferir SQL antes de repetir carga; preserve fontes e tarefas.'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
