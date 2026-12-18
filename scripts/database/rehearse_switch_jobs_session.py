"""Native SQL/DPAPI session rehearsal with synthetic jobs in a NEW private database."""

import json
from contextlib import contextmanager, closing
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database import postgresql_backup as recovery
from scripts.database import rehearse_switch_update_jobs as rehearsal
from services.switch_update_jobs_repository import COLUMNS, SwitchUpdateJobsRepository, SwitchJobsError
from services.switch_update_jobs_session import SwitchJobsSession
from services.switch_update_jobs_vault import SwitchJobsVault


def synthetic_job(identifier='session-probe'):
    stamp = '2026-01-01T00:00:00+00:00'
    row = {key: '' for key in COLUMNS['jobs']}
    row.update(id=identifier, owner='isolated-test', created_at_utc=stamp, scheduled_at_utc=stamp,
               timezone_name='UTC', status='scheduled', url='https://rehearsal.invalid',
               host='rehearsal.invalid', username_ref='synthetic-user', credential_ref=b'opaque',
               percent=0, attempt_count=0, max_attempts=3, is_core=0, firmware_path=None,
               error=None, started_at_utc=None, finished_at_utc=None,
               log_relative_path=None, result_code=None, scheduled_day_brasilia='2026-01-01')
    return row


def insert(session, identifier='session-probe'):
    row = synthetic_job(identifier)
    columns = tuple('username' if key == 'username_ref' else 'credential_blob' if key == 'credential_ref'
                    else key for key in COLUMNS['jobs'])
    session.execute('INSERT INTO scheduled_updates (' + ','.join(columns) + ') VALUES (' +
                    ','.join('?' for _ in columns) + ')', tuple(row.values()))


def require(condition):
    if condition is not True:
        raise SwitchJobsError('conflito')


def exercise(factory, validator, vault):
    """No scheduler/executor import; only synthetic persistence operations."""
    def session():
        return SwitchJobsSession(vault, connection_factory=factory, identity_validator=validator)

    with closing(session()) as first, closing(session()) as second:
        first.execute('BEGIN IMMEDIATE')
        insert(first)
        require(first.execute('SELECT COUNT(*) FROM scheduled_updates').fetchone()[0] == 1)
        first.rollback()
        require(second.execute('SELECT COUNT(*) FROM scheduled_updates').fetchone()[0] == 0)
        insert(first)
        # Contending BEGIN must fail while the first connection holds the fence.
        first.execute('BEGIN IMMEDIATE')
        try:
            second.execute('BEGIN IMMEDIATE')
        except SwitchJobsError as error:
            require(error.code == 'conflito')
        else:
            raise SwitchJobsError('conflito')
        require(first.execute("UPDATE scheduled_updates SET status='running',attempt_count=attempt_count+1 "
                              "WHERE id=? AND status='scheduled'", ('session-probe',)).rowcount == 1)
        first.commit()
        require(second.execute("SELECT COUNT(*) FROM scheduled_updates WHERE status='scheduled'").fetchone()[0] == 0)
        try:
            insert(second, 'duplicate-host')
        except SwitchJobsError as error:
            require(error.code == 'conflito')
        else:
            raise SwitchJobsError('conflito')
        first.execute("INSERT INTO switch_update_attempts (schedule_id,attempt_number,started_at_utc,status,message) "
                      "VALUES (?,?,?,'running',?)", ('session-probe', 1, '2026-01-01T00:00:00+00:00', 'synthetic'))
        require(first.execute('SELECT id FROM switch_update_attempts').fetchone()[0] == 1)
        row = first.execute('SELECT * FROM scheduled_updates WHERE id=?', ('session-probe',)).fetchone()
        require(row['username'] == 'synthetic-user' and row['credential_blob'] == b'opaque')
        first.execute('BEGIN IMMEDIATE')
        first.execute("UPDATE scheduled_updates SET status='completed',credential_blob=NULL WHERE id=?", ('session-probe',))
        first.execute("UPDATE switch_update_attempts SET status='completed' WHERE schedule_id=?", ('session-probe',))
        first.commit()
        insert(second, 'cancel-probe')
        second.execute("UPDATE scheduled_updates SET status='cancelled',credential_blob=NULL WHERE id=?", ('cancel-probe',))
        require(second.execute('SELECT credential_blob FROM scheduled_updates WHERE id=?', ('cancel-probe',)).fetchone()[0] is None)
        require(second.execute('SELECT COUNT(*) FROM scheduled_updates').fetchone()[0] == 2)
    return {'rollback_de_job_conferido': True, 'commit_e_releitura_conferidos': True,
            'disputa_entre_conexoes_conferida': True, 'host_duplicado_bloqueado': True,
            'contador_nativo_conferido': True, 'referencias_dpapi_relegidas': True,
            'conclusao_e_cancelamento_conferidos': True}


def private_directory(directory):
    directory.mkdir()  # New empty directory only, no permission changes on existing content.
    policy = r"""
$ErrorActionPreference='Stop'
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
$acl=New-Object Security.AccessControl.DirectorySecurity
$acl.SetAccessRuleProtection($true,$false)
$acl.SetOwner($sid)
foreach($value in @($sid.Value,'S-1-5-18','S-1-5-32-544')) {
 $identity=New-Object Security.Principal.SecurityIdentifier($value)
 $rule=New-Object Security.AccessControl.FileSystemAccessRule($identity,'FullControl','ContainerInherit,ObjectInherit','None','Allow')
 $acl.AddAccessRule($rule)
}
Set-Acl -LiteralPath $env:SENTINEL_JOBS_REHEARSAL_DIRECTORY -AclObject $acl
"""
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', policy],
                            env=dict(os.environ, SENTINEL_JOBS_REHEARSAL_DIRECTORY=str(directory)),
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=15, check=False)
    require(result.returncode == 0)


def run(connect, password, progress, *, extra_probe=None):
    # There is deliberately no parameter accepting a destination database name.
    now = datetime.now(timezone.utc)
    suffix = now.strftime('%Y%m%d_%H%M%S_') + f'{now.microsecond // 1000:03d}'
    database = rehearsal.isolated_database('sentinel_switch_jobs_rehearsal_' + suffix)
    progress['stage'] = 'criacao_banco_sintetico'
    from psycopg import sql
    with connect(host='127.0.0.1', port=5433, dbname='sentinel', user='sentinel_admin', password=password,
                 connect_timeout=5, autocommit=True, options='-c search_path=pg_catalog') as connection:
        with connection.cursor() as cursor:
            recovery.identity(cursor, database='sentinel', user='sentinel_admin', admin=True)
            cursor.execute(sql.SQL('CREATE DATABASE {} OWNER sentinel_admin TEMPLATE template0 ALLOW_CONNECTIONS false').format(sql.Identifier(database)))
            cursor.execute(sql.SQL('REVOKE CONNECT ON DATABASE {} FROM PUBLIC').format(sql.Identifier(database)))
            cursor.execute(sql.SQL('ALTER DATABASE {} ALLOW_CONNECTIONS true').format(sql.Identifier(database)))
    with rehearsal.connect_admin(connect, database, password) as connection:
        with connection.cursor() as cursor:
            rehearsal.identity(cursor, database)
            cursor.execute('CREATE SCHEMA operacional AUTHORIZATION sentinel_owner')
            cursor.execute('GRANT USAGE ON SCHEMA operacional TO sentinel_collector')
    progress['stage'] = 'schema_isolado'
    rehearsal.prepare_schema(connect, database, password, progress)
    progress['stage'] = 'cofre_sintetico_restrito'
    directory = recovery.BACKUP_ROOT / ('firmware-session-' + suffix)
    private_directory(directory)
    vault = SwitchJobsVault(directory)

    @contextmanager
    def factory(*, read_only=False):
        with rehearsal.connect_admin(connect, database, password, read_only=read_only) as connection:
            yield connection

    def validator(cursor):
        rehearsal.identity(cursor, database)
        # Exercise the permissions granted by 051, not admin privileges.
        cursor.execute('SET LOCAL ROLE sentinel_collector')

    progress['stage'] = 'inicializacao_sintetica'
    empty = {'version': 1, 'jobs': [], 'attempts': [], 'drafts': [], 'last_attempt_id': 0}
    SwitchUpdateJobsRepository(connection_factory=factory, identity_validator=validator).initialize(
        empty, verify_source=lambda: True, verify_references=lambda refs: not refs)
    progress['stage'] = 'transacoes_sinteticas'
    checks = exercise(factory, validator, vault)
    if extra_probe is not None:
        progress['stage'] = 'fluxos_scheduler_sintetico'
        checks.update(extra_probe(factory, validator, vault, directory))
    return {'modo': 'ensaio_nativo_sessao_firmware', **checks, 'banco_isolado': database,
            'dados_sinteticos_confirmados_somente_no_isolado': True,
            'permissoes_collector_exercitadas': True, 'cofre_producao_alterado': False,
            'backend_alterado': False, 'sqlite_acessado': False, 'scheduler_importado': False,
            'jobs_executados': False, 'equipamentos_consultados': False,
            'banco_e_cofre_sinteticos_mantidos': True}


def main():
    progress = {'stage': 'ambiente'}
    password = None
    try:
        recovery.runtime_guard()
        recovery.assert_backup_directory()
        import psycopg
        progress['stage'] = 'senha_sql_admin'
        password = recovery.admin_password(gui=True)
        report = run(psycopg.connect, password, progress)
        print(json.dumps(report, ensure_ascii=True, indent=2))
        return 0
    except Exception as error:
        print(json.dumps({'modo': 'ensaio_sessao_firmware_nao_confirmado', 'etapa': progress['stage'],
                          'codigo': error.code if isinstance(error, SwitchJobsError) else 'indisponivel',
                          'backend_alterado': False, 'jobs_executados': False,
                          'orientacao': 'Envie o retorno; preserve o banco isolado. Nenhuma ativacao foi executada.'}))
        return 1
    finally:
        password = None


if __name__ == '__main__':
    raise SystemExit(main())
