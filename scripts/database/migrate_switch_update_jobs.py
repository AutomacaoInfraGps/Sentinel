"""Closed firmware history cutover operations. No scheduler import or device execution."""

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

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database import postgresql_backup as recovery
from scripts.database import simulate_switch_update_jobs as simulation
from scripts.database.rehearse_switch_update_jobs import TABLE_COLUMNS, DDL
from services import switch_update_jobs_repository as repository
from services.switch_update_jobs_vault import SwitchJobsVault, DIRECTORY, verify_directory

FOLDER = re.compile(r'switch-jobs-cutover-[0-9]{8}_[0-9]{6}_[0-9]{3}')
CUTOVER_ROOT = Path(r'E:\Sentinel\PostgreSQL\backups')


def worker_name():
    from services.switch_update_jobs_storage import _unique
    payload = json.loads((ROOT / 'environment.json').read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
    config = payload.get('switch_update', {})
    name = config.get('task_name') or 'SentinelSwitchUpdateWorker'
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_. -]{1,120}', name):
        raise repository.SwitchJobsError('dados_invalidos')
    return name.strip()


def require_stopped():
    from scripts.database.migrate_vm_runtime import require_stopped_web
    require_stopped_web()
    policy = r"""
$ErrorActionPreference='Stop'
foreach($name in @('AutomacaoWebStartup',$env:SENTINEL_JOBS_TASK)) {
 $task=Get-ScheduledTask -TaskName $name -ErrorAction Stop
 if ($task.Settings.Enabled -or $task.State -eq 'Running') { exit 1 }
}
$workers=@(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
 $_.ProcessId -ne $PID -and $_.CommandLine -and
 ($_.CommandLine -match 'services[.\\/]switch_update_v01[.\\/](worker|scheduler)' -or
  $_.CommandLine -match 'executar_switch_update_worker[.]bat')
})
if ($workers.Count -gt 0) { exit 1 }
"""
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', policy],
        env=dict(os.environ, SENTINEL_JOBS_TASK=worker_name()), stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=False)
    if result.returncode != 0:
        raise repository.SwitchJobsError('fonte_ativa')


def frozen_path(path):
    path = Path(path)
    if (path.name != 'historico.sqlite3' or path.parent.parent != CUTOVER_ROOT
            or not FOLDER.fullmatch(path.parent.name)):
        raise repository.SwitchJobsError('dados_invalidos')
    verify_directory(path.parent)
    if path.exists():
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise repository.SwitchJobsError('dados_invalidos')
    return path


def freeze(path, *, source=simulation.source.DATABASE):
    destination = frozen_path(path)
    before = simulation.read_history(source)
    # Reserve only a new file. sqlite backup includes committed WAL pages and
    # never opens the original for writes or imports the scheduler.
    with destination.open('xb'):
        pass
    with closing(sqlite3.connect(Path(source).resolve().as_uri() + '?mode=ro', uri=True, timeout=2)) as original:
        original.execute('PRAGMA query_only=ON')
        with closing(sqlite3.connect(destination)) as copied:
            original.backup(copied)
    result = simulation.read_history(destination)
    if (before.source_fingerprint != result.source_fingerprint
            or simulation.read_history(source).source_fingerprint != result.source_fingerprint):
        raise repository.SwitchJobsError('conflito')
    return result


def inspect_schema(cursor):
    cursor.execute('SELECT table_name,column_name FROM information_schema.columns '
                   "WHERE table_schema='operacional' AND table_name=ANY(%s)", (list(TABLE_COLUMNS),))
    found = {}
    for table, column in cursor.fetchall():
        found.setdefault(table, set()).add(column)
    # information_schema hides columns when privileges are missing. Catalog
    # presence must agree before treating a production schema as absent.
    cursor.execute('SELECT c.relname,c.relkind FROM pg_catalog.pg_class c '
                   'JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace '
                   "WHERE n.nspname='operacional' AND c.relname=ANY(%s)", (list(TABLE_COLUMNS),))
    physical = set(cursor.fetchall())
    cursor.execute("SELECT to_regprocedure('operacional.next_switch_update_attempt_id()') IS NOT NULL")
    function = cursor.fetchone()
    if not found and not physical and function == (False,):
        return 'ausente'
    if (found != TABLE_COLUMNS or physical != {(table, 'r') for table in TABLE_COLUMNS}
            or function != (True,)):
        raise repository.SwitchJobsError('conflito')
    return 'presente'


def state(repo):
    with repo._cursor() as cursor:
        schema = inspect_schema(cursor)
        if schema == 'ausente':
            return None, False
        cursor.execute(repository.READ_MARKER)
        marker = cursor.fetchone()
        if marker is None:
            for table in TABLE_COLUMNS:
                cursor.execute('SELECT count(*) FROM operacional.' + table)
                if cursor.fetchone() != (0,):
                    raise repository.SwitchJobsError('conflito')
            return None, True
        return repository._read(cursor), False


def check(repo, *, prepared=None, vault=None):
    snapshot, empty = state(repo)
    report = {'modo': 'conferencia_sql_somente_leitura', 'postgresql_acessado': True,
              'autoridade_inicializada': snapshot is not None, 'destino_vazio': empty,
              'relatorio_sql_validado': snapshot is not None, 'backend_alterado': False,
              'sqlite_lido': prepared is not None, 'jobs_executados': False}
    if snapshot is not None:
        report.update(revisao=snapshot.revision, agendamentos=len(snapshot.payload['jobs']),
                      tentativas=len(snapshot.payload['attempts']), rascunhos=len(snapshot.payload['drafts']),
                      digest_carga=repository.public_digest(snapshot.payload))
        if prepared is not None:
            if (snapshot.revision != 1 or snapshot.payload != prepared.payload
                    or vault is None or vault.verify_usernames(prepared.usernames) is not True):
                raise repository.SwitchJobsError('conflito')
            report['conteudo_integral_e_referencias_conferem'] = True
    return report


def apply(repo, prepared, vault, expected_digest, *, verify_source):
    if repository.public_digest(prepared.payload) != expected_digest:
        raise repository.SwitchJobsError('conflito')
    current, empty = state(repo)
    if current is not None or not empty:
        raise repository.SwitchJobsError('conflito')
    if vault.verify_usernames(prepared.usernames) is not True:
        raise repository.SwitchJobsError('credenciais_pendentes')
    expected = {ref for ref, _ in prepared.usernames}
    snapshot = repo.initialize(prepared.payload, verify_source=verify_source,
        verify_references=lambda refs: set(refs) == expected and vault.verify_usernames(prepared.usernames))
    return {'modo': 'carga_sql_confirmada', 'commit_executado': True, 'revisao': snapshot.revision,
            'agendamentos': len(snapshot.payload['jobs']), 'tentativas': len(snapshot.payload['attempts']),
            'digest_carga': repository.public_digest(snapshot.payload), 'backend_alterado': False,
            'jobs_executados': False}


def prepare_schema():
    import psycopg
    password = recovery.admin_password(gui=True)
    try:
        with psycopg.connect(host='127.0.0.1', port=5433, dbname='sentinel', user='sentinel_admin',
                password=password, autocommit=True, connect_timeout=5, options='-c search_path=pg_catalog') as connection:
            with connection.cursor() as cursor:
                recovery.identity(cursor, database='sentinel', user='sentinel_admin', admin=True)
                status = inspect_schema(cursor)
                if status == 'ausente':
                    sql = DDL.read_text(encoding='utf-8')
                    if not sql.startswith('\\set ON_ERROR_STOP on\n'):
                        raise repository.SwitchJobsError('dados_invalidos')
                    cursor.execute(sql.split('\n', 1)[1], prepare=False)
                    while cursor.nextset():
                        pass
                if inspect_schema(cursor) != 'presente':
                    raise repository.SwitchJobsError('conflito')
        return {'schema_sql_confirmado': True, 'schema_sql_aplicado': status == 'ausente',
                'backend_alterado': False, 'jobs_executados': False}
    finally:
        password = None


def ensure_vault():
    if not DIRECTORY.exists():
        # Existing parent/current-user vault is not modified. Restrict a NEW
        # empty dedicated folder before any encrypted credential is written.
        from scripts.database.rehearse_switch_jobs_session import private_directory
        for verify_parent in DIRECTORY.parents:
            info = verify_parent.stat()
            if (not stat.S_ISDIR(info.st_mode)
                    or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise repository.SwitchJobsError('credenciais_pendentes')
        private_directory(DIRECTORY)
    return SwitchJobsVault()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--freeze-to', type=Path)
    mode.add_argument('--prepare-schema', action='store_true')
    mode.add_argument('--prepare-vault', action='store_true')
    mode.add_argument('--apply', action='store_true')
    mode.add_argument('--check-database', action='store_true')
    mode.add_argument('--probe-primary', action='store_true')
    mode.add_argument('--check-backup', type=Path)
    parser.add_argument('--source', type=Path)
    parser.add_argument('--expected-digest')
    parser.add_argument('--verify-source', action='store_true')
    args = parser.parse_args(argv)
    stage = 'ambiente'
    try:
        recovery.runtime_guard()
        if ROOT != Path(r'C:\Automacao'):
            raise repository.SwitchJobsError('conflito')
        from services.switch_firmware_inventory_storage import enabled as inventory_enabled
        if inventory_enabled() is not True:
            raise repository.SwitchJobsError('conflito')
        if args.verify_source and not args.check_database:
            raise repository.SwitchJobsError('dados_invalidos')
        write = bool(args.freeze_to or args.prepare_schema or args.prepare_vault or args.apply)
        if write or args.verify_source:
            stage = 'escritores_parados'
            require_stopped()
        if args.check_backup:
            stage = 'integridade_backup'
            recovery.assert_backup_directory()
            dump, _ = recovery.load_manifest(args.check_backup)
            report = {'backup_confirmado': True, 'arquivo': dump.name, 'backend_alterado': False}
        elif args.prepare_schema:
            stage = 'ddl_051'
            report = prepare_schema()
        elif args.check_database:
            stage = 'conferencia_sql'
            prepared = simulation.read_history(frozen_path(args.source)) if args.verify_source else None
            report = check(repository.SwitchUpdateJobsRepository(), prepared=prepared,
                           vault=SwitchJobsVault() if prepared else None)
        elif args.probe_primary:
            stage = 'selecao_sql'
            from services.switch_update_jobs_storage import enabled, connect
            if enabled() is not True:
                raise repository.SwitchJobsError('conflito')
            report = check(repository.SwitchUpdateJobsRepository())
            if report['autoridade_inicializada'] is not True:
                raise repository.SwitchJobsError('nao_inicializado')
            with closing(connect()) as connection:
                connection.execute('SELECT id,username FROM scheduled_updates LIMIT 100').fetchall()
            report.update(backend='postgresql_exclusivo', fallback_sqlite=False, referencias_dpapi_lidas=True)
        elif args.freeze_to:
            stage = 'copia_sqlite_congelada'
            prepared = freeze(args.freeze_to)
            report = {**prepared.summary(), 'modo': 'historico_congelado', 'copia_criada': True}
        else:
            stage = 'leitura_fonte'
            prepared = simulation.read_history(frozen_path(args.source) if args.source else simulation.source.DATABASE)
            if args.prepare_vault or args.apply:
                if args.source is None:
                    raise repository.SwitchJobsError('dados_invalidos')
                if simulation.read_history().source_fingerprint != prepared.source_fingerprint:
                    raise repository.SwitchJobsError('conflito')
                stage = 'referencias_dpapi'
                vault = ensure_vault() if args.prepare_vault else SwitchJobsVault()
                if args.prepare_vault:
                    created = vault.prepare_usernames(prepared.usernames)
                    if vault.verify_usernames(prepared.usernames) is not True:
                        raise repository.SwitchJobsError('credenciais_pendentes')
                    report = {'modo': 'referencias_historicas_dpapi_confirmadas', 'referencias_novas': created,
                              'referencias_conferidas': len(prepared.usernames), 'backend_alterado': False}
                else:
                    from services.switch_update_jobs_storage import CONFIG_PATH, REQUIRED_PATH
                    if CONFIG_PATH.exists() or REQUIRED_PATH.exists():
                        raise repository.SwitchJobsError('conflito')
                    stage = 'carga_sql'
                    def unchanged():
                        return (simulation.read_history(args.source).source_fingerprint == prepared.source_fingerprint
                                and simulation.read_history().source_fingerprint == prepared.source_fingerprint)
                    report = apply(repository.SwitchUpdateJobsRepository(), prepared, vault, args.expected_digest,
                                   verify_source=unchanged)
            else:
                report = prepared.summary()
        print(json.dumps(report, ensure_ascii=True, indent=2))
        return 0
    except Exception as error:
        print(json.dumps({'modo': 'operacao_jobs_nao_confirmada', 'etapa': stage,
            'codigo': error.code if isinstance(error, repository.SwitchJobsError) else 'indisponivel',
            'resultado_de_commit_incerto_possivel': stage == 'carga_sql', 'backend_ativado_pelo_script': False,
            'orientacao': 'Conferir SQL antes de repetir gravacao; preserve tarefas e arquivos.'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
