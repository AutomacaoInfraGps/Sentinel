from contextlib import ExitStack, nullcontext, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from scripts.database import postgresql_backup as module


class SQL(str):
    """Minimal driver stand-in; tests exercise orchestration without a PostgreSQL installation."""
    def format(self, *args):
        return SQL(str.format(self, *args))


class PostgreSQLBackupTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        root_patch = patch.object(module, 'BACKUP_ROOT', self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        self.tables = [{'schema': 'operacional', 'table': 'fixture', 'rows': 2, 'sha256': 'a' * 64}]
        driver = SimpleNamespace(connect=Mock(), sql=SimpleNamespace(
            SQL=SQL, Identifier=lambda text: '"' + text.replace('"', '""') + '"'))
        driver_patch = patch.dict(sys.modules, {'psycopg': driver})
        driver_patch.start()
        self.addCleanup(driver_patch.stop)

    def pair(self):
        dump = self.root / 'sentinel-20261217T180000000000Z.dump'
        dump.write_bytes(b'PRIVATE_DUMP')
        path = dump.with_suffix('.json')
        path.write_text(json.dumps({'version': 1, 'database': 'sentinel', 'tables': self.tables,
                                    'dump_sha256': module.file_hash(dump)}), encoding='utf-8')
        return path

    def connection(self):
        connection, cursor = MagicMock(), MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        return connection, cursor

    def test_runtime_and_ambient_libpq_options_are_guarded(self):
        with patch.dict(os.environ, {'COMPUTERNAME': 'DEV'}, clear=True):
            with self.assertRaises(module.BackupError):
                module.runtime_guard()
        with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'PGHOSTADDR': 'PRIVATE'}, clear=True), \
                patch.object(module.os, 'name', 'nt'):
            with self.assertRaisesRegex(module.BackupError, 'ambiente_libpq'):
                module.runtime_guard()

    def test_child_process_never_gets_password_on_command_line_or_inherited_routing(self):
        with patch.dict(os.environ, {'PGHOSTADDR': 'PRIVATE', 'PGSERVICE': 'PRIVATE',
                                     'PGOPTIONS': 'PRIVATE'}), \
                patch.object(module.subprocess, 'run', return_value=SimpleNamespace(returncode=0)) as run:
            module.invoke_pg('pg_dump.exe', module.connection_args('sentinel_collector', 'sentinel'),
                             password='SECRET_PRIVATE')
            args, kwargs = run.call_args
            self.assertNotIn('SECRET_PRIVATE', repr(args))
            # Capture values while subprocess.run is active: invoke_pg clears its local env afterward.
            self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
            self.assertEqual(kwargs['stderr'], subprocess.DEVNULL)
        env = module.child_environment('SECRET_PRIVATE', read_only=True)
        self.assertNotIn('PGHOSTADDR', env)
        self.assertNotIn('PGSERVICE', env)
        self.assertIn('default_transaction_read_only=on', env['PGOPTIONS'])
        self.assertEqual(env['PGPASSWORD'], 'SECRET_PRIVATE')

    def test_nonzero_exit_is_sanitized(self):
        with patch.object(module.subprocess, 'run', return_value=SimpleNamespace(returncode=1)):
            with self.assertRaisesRegex(module.BackupError, '^ferramenta_postgresql_falhou$'):
                module.invoke_pg('pg_dump.exe', [])

    def test_preflight_counts_permission_gaps_without_names_or_grants(self):
        cursor = Mock()
        cursor.fetchall.return_value = [('r', 50, 0, 0), ('S', 4, 2, 0)]
        cursor.fetchone.return_value = (0,)
        report = module.privileges(cursor)
        self.assertEqual(report['objetos_sem_select'], 2)
        self.assertFalse(report['backup_com_credencial_existente_permitido'])
        self.assertTrue(all(call.args[0].startswith('SELECT') for call in cursor.execute.call_args_list))
        cursor.fetchall.return_value = [('r', 50, 0, 0), ('S', 4, 0, 0)]
        self.assertTrue(module.privileges(cursor)['backup_com_credencial_existente_permitido'])
        for rows in ([('r', 50, 0, 1)], [('r', 50, 0, 0), ('f', 1, 0, 0)]):
            cursor.fetchall.return_value = rows
            self.assertFalse(module.privileges(cursor)['backup_com_credencial_existente_permitido'])

    def test_fingerprints_ignore_row_order_but_detect_changes_and_duplicates(self):
        def run(rows):
            cursor = MagicMock()
            cursor.fetchall.return_value = [('operacional', 'fixture')]
            cursor.__iter__.side_effect = lambda: iter((row,) for row in rows)
            return module.table_fingerprints(cursor)
        self.assertEqual(run(['{"a":1}', '{"a":2}']), run(['{"a":2}', '{"a":1}']))
        self.assertNotEqual(run(['{"a":1}', '{"a":2}']), run(['{"a":1}', '{"a":1}']))
        self.assertNotIn('PRIVATE', json.dumps(run(['{"secret":"PRIVATE"}'])))

    def test_atomic_status_can_replace_previous_status_without_fixed_partial_name(self):
        path = self.root / 'status.json'
        module.atomic_json(path, {'value': 1})
        module.atomic_json(path, {'value': 2})
        self.assertEqual(json.loads(path.read_text()), {'value': 2})
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_manifest_rejects_arbitrary_path_wrong_database_and_corrupted_dump(self):
        path = self.pair()
        self.assertEqual(module.load_manifest(path)[1]['tables'], self.tables)
        with self.assertRaises(module.BackupError):
            module.load_manifest(self.root / 'ultimo-backup.json')
        dump = path.with_suffix('.dump')
        dump.write_bytes(b'CORRUPTED')
        with self.assertRaisesRegex(module.BackupError, 'integridade_backup'):
            module.load_manifest(path)

    def test_backup_keeps_exported_snapshot_open_and_publishes_only_after_dump_check(self):
        connection, cursor = self.connection()
        cursor.fetchone.side_effect = [(1000,), ('SNAPSHOT',)]
        events = []
        def tool(name, args, **kwargs):
            events.append(name)
            connection.__exit__.assert_not_called() if name == 'pg_dump.exe' else None
            if name == 'pg_dump.exe':
                self.assertIn('--snapshot=SNAPSHOT', args)
                self.assertIn('--dbname=sentinel', args)
                file = next(arg.split('=', 1)[1] for arg in args if arg.startswith('--file='))
                Path(file).write_bytes(b'VALID_PRIVATE_DUMP')
            else:
                self.assertFalse(list(self.root.glob('*.json')))
        with patch.object(module, 'assert_backup_directory'), \
                patch.object(module.shutil, 'disk_usage', return_value=SimpleNamespace(free=50 * 1024**3)), \
                patch('core.secret_store._InterprocessFileLock', return_value=nullcontext()), \
                patch('core.secret_store.JsonSecretStore') as vault, \
                patch('services.operational_postgres.connect_collector', return_value=connection) as connect, \
                patch.object(module, 'begin_read'), patch.object(module, 'identity'), \
                patch.object(module, 'privileges', return_value={'backup_com_credencial_existente_permitido': True}), \
                patch.object(module, 'table_fingerprints', return_value=self.tables), \
                patch.object(module, 'invoke_pg', side_effect=tool):
            vault.return_value.get.return_value = 'SECRET_PRIVATE'
            result = module.backup()
        connect.assert_called_once_with(read_only=True)
        self.assertTrue(result['backup_confirmado'])
        self.assertEqual(events, ['pg_dump.exe', 'pg_restore.exe'])
        self.assertNotIn('PRIVATE', json.dumps(result))
        path = (self.root / result['arquivo']).with_suffix('.json')
        self.assertEqual(module.load_manifest(path)[1]['tables'], self.tables)

    def test_restore_creates_only_new_database_and_compares_to_saved_snapshot(self):
        path = self.pair()
        admin, admin_cursor = self.connection()
        restored, restored_cursor = self.connection()
        admin_cursor.fetchone.return_value = None
        with patch.object(module, 'assert_backup_directory'), \
                patch('getpass.getpass', return_value='SECRET_PRIVATE'), \
                patch('psycopg.connect', side_effect=[admin, restored]) as connect, \
                patch.object(module, 'identity'), patch.object(module, 'begin_read'), \
                patch.object(module, 'table_fingerprints', return_value=self.tables), \
                patch.object(module, 'invoke_pg') as tool:
            report = module.test_restore(path)
        target = report['banco_isolado']
        self.assertRegex(target, module.RESTORE_NAME)
        self.assertNotEqual(target, 'sentinel')
        self.assertEqual(connect.call_args_list[0].kwargs['dbname'], 'sentinel')
        self.assertEqual(connect.call_args_list[1].kwargs['dbname'], target)
        self.assertIn('default_transaction_read_only=on', connect.call_args_list[1].kwargs['options'])
        args = tool.call_args.args[1]
        self.assertIn('--dbname=' + target, args)
        self.assertIn('--single-transaction', args)
        self.assertNotIn('--clean', args)
        self.assertNotIn('--create', args)
        ddl = [str(call.args[0]) for call in admin_cursor.execute.call_args_list]
        self.assertTrue(any('REVOKE ALL ON DATABASE' in sql for sql in ddl))
        self.assertTrue(report['dados_conferem_com_snapshot_backup'])
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_corrupted_backup_blocks_restore_before_password_or_sql(self):
        path = self.pair()
        path.with_suffix('.dump').write_bytes(b'BAD')
        with patch.object(module, 'assert_backup_directory'), \
                patch('psycopg.connect') as connect, patch('getpass.getpass') as password:
            with self.assertRaises(module.BackupError):
                module.test_restore(path)
        connect.assert_not_called()
        password.assert_not_called()

    def test_mismatch_does_not_publish_restore_receipt_and_retains_target_diagnostic(self):
        path = self.pair()
        admin, admin_cursor = self.connection()
        restored, _ = self.connection()
        admin_cursor.fetchone.return_value = None
        with patch.object(module, 'assert_backup_directory'), patch('getpass.getpass', return_value='PRIVATE'), \
                patch('psycopg.connect', side_effect=[admin, restored]), \
                patch.object(module, 'identity'), patch.object(module, 'begin_read'), \
                patch.object(module, 'table_fingerprints', return_value=[]), patch.object(module, 'invoke_pg'):
            with self.assertRaises(module.BackupError) as caught:
                module.test_restore(path)
        self.assertRegex(caught.exception.isolated_database, module.RESTORE_NAME)
        self.assertFalse(list(self.root.glob('*.restauracao.json')))

    def test_cli_outputs_no_raw_exception_or_password(self):
        output = StringIO()
        with patch.object(module, 'runtime_guard'), \
                patch.object(module, 'backup', side_effect=RuntimeError('SECRET_PRIVATE')), redirect_stdout(output):
            self.assertEqual(module.main(['--backup']), 1)
        self.assertNotIn('PRIVATE', output.getvalue())
        self.assertEqual(json.loads(output.getvalue())['codigo'], 'indisponivel')

    def test_backup_failure_never_publishes_completion_or_uses_another_role(self):
        for failure in ('permissions', 'disk', 'dump'):
            with self.subTest(failure=failure), ExitStack() as stack:
                connection, cursor = self.connection()
                cursor.fetchone.side_effect = [(1000,), ('SNAPSHOT',)]
                stack.enter_context(patch.object(module, 'assert_backup_directory'))
                stack.enter_context(patch.object(module.shutil, 'disk_usage', return_value=SimpleNamespace(
                    free=1 if failure == 'disk' else 50 * 1024**3)))
                stack.enter_context(patch('core.secret_store._InterprocessFileLock', return_value=nullcontext()))
                stack.enter_context(patch('core.secret_store.JsonSecretStore'))
                connect = stack.enter_context(patch('services.operational_postgres.connect_collector', return_value=connection))
                stack.enter_context(patch.object(module, 'identity'))
                stack.enter_context(patch.object(module, 'begin_read'))
                stack.enter_context(patch.object(module, 'privileges', return_value={
                    'backup_com_credencial_existente_permitido': failure != 'permissions'}))
                stack.enter_context(patch.object(module, 'table_fingerprints', return_value=self.tables))
                tool = stack.enter_context(patch.object(module, 'invoke_pg', side_effect=module.BackupError('dump_falhou')))
                with self.assertRaises(module.BackupError):
                    module.backup()
                self.assertFalse(list(self.root.glob('*.json')))
                if failure == 'disk':
                    connect.assert_not_called()
                else:
                    connect.assert_called_once_with(read_only=True)
                if failure != 'dump':
                    tool.assert_not_called()

    def test_read_transaction_is_explicit_and_identity_rejects_aegis_port(self):
        cursor = Mock()
        module.begin_read(cursor)
        self.assertIn('READ ONLY', cursor.execute.call_args_list[0].args[0])
        cursor.fetchone.return_value = ('sentinel', 'sentinel_collector', 5432, 'sentinel_owner')
        with self.assertRaisesRegex(module.BackupError, 'instancia_divergente'):
            module.identity(cursor, database='sentinel', user='sentinel_collector')

    def test_existing_restore_database_is_not_reused_or_overwritten(self):
        path = self.pair()
        admin, cursor = self.connection()
        cursor.fetchone.return_value = (1,)
        with patch.object(module, 'assert_backup_directory'), patch('getpass.getpass', return_value='PRIVATE'), \
                patch('psycopg.connect', return_value=admin), patch.object(module, 'identity'), \
                patch.object(module, 'invoke_pg') as tool:
            with self.assertRaisesRegex(module.BackupError, 'destino_ja_existe'):
                module.test_restore(path)
        tool.assert_not_called()
        self.assertTrue(all(call.args[0].startswith('SELECT') for call in cursor.execute.call_args_list))

    def test_preflight_cli_returns_failure_when_existing_role_cannot_back_up(self):
        report = {'backup_com_credencial_existente_permitido': False, 'sequencias_sem_select': 4}
        output = StringIO()
        with patch.object(module, 'runtime_guard'), patch.object(module, 'preflight', return_value=report), \
                patch.object(module, 'backup') as backup, redirect_stdout(output):
            self.assertEqual(module.main(['--preflight']), 1)
        backup.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())['sequencias_sem_select'], 4)

    def test_admin_connection_failure_reports_stage_and_sqlstate_without_raw_text(self):
        path = self.pair()
        error = RuntimeError('PASSWORD_PRIVATE HOST_PRIVATE')
        error.sqlstate = '28P01'
        output = StringIO()
        with patch.object(module, 'runtime_guard'), patch.object(module, 'assert_backup_directory'), \
                patch('getpass.getpass', return_value='SECRET_PRIVATE'), \
                patch('psycopg.connect', side_effect=error) as connect, redirect_stdout(output):
            self.assertEqual(module.main(['--test-restore', str(path)]), 1)
        report = json.loads(output.getvalue())
        self.assertEqual(report['subetapa'], 'conexao_admin')
        self.assertEqual(report['sqlstate'], '28P01')
        self.assertNotIn('PRIVATE', output.getvalue())
        self.assertNotIn('banco_isolado_mantido', report)
        self.assertEqual(connect.call_args.kwargs['dbname'], 'sentinel')

    def test_uncertain_create_reports_reserved_name_without_asserting_creation(self):
        path = self.pair()
        admin, cursor = self.connection()
        cursor.fetchone.return_value = None
        def execute(statement, *args):
            if str(statement).startswith('CREATE DATABASE'):
                raise RuntimeError('PRIVATE')
        cursor.execute.side_effect = execute
        with patch.object(module, 'assert_backup_directory'), patch('getpass.getpass', return_value='PRIVATE'), \
                patch('psycopg.connect', return_value=admin), patch.object(module, 'identity'):
            with self.assertRaises(RuntimeError) as caught:
                module.test_restore(path)
        self.assertEqual(caught.exception.restore_stage, 'criacao_banco_isolado')
        self.assertRegex(caught.exception.reserved_database, module.RESTORE_NAME)
        self.assertFalse(hasattr(caught.exception, 'isolated_database'))

    def test_gui_password_supports_paste_and_destroys_window_without_printing(self):
        root = Mock()
        dialog = Mock(return_value='SECRET_PRIVATE')
        tk = SimpleNamespace(Tk=Mock(return_value=root), simpledialog=SimpleNamespace(askstring=dialog))
        with patch.dict(sys.modules, {'tkinter': tk}), patch('getpass.getpass') as console, \
                redirect_stdout(StringIO()) as output:
            self.assertEqual(module.admin_password(gui=True), 'SECRET_PRIVATE')
        self.assertEqual(dialog.call_args.kwargs['show'], '*')
        root.destroy.assert_called_once_with()
        console.assert_not_called()
        self.assertEqual(output.getvalue(), '')

    def test_cancelled_gui_does_not_connect_or_create_database(self):
        path = self.pair()
        root = Mock()
        tk = SimpleNamespace(Tk=Mock(return_value=root), simpledialog=SimpleNamespace(askstring=Mock(return_value=None)))
        with patch.object(module, 'assert_backup_directory'), patch.dict(sys.modules, {'tkinter': tk}), \
                patch('psycopg.connect') as connect:
            with self.assertRaises(module.BackupError) as caught:
                module.test_restore(path, gui=True)
        self.assertEqual(caught.exception.restore_stage, 'entrada_senha')
        root.destroy.assert_called_once_with()
        connect.assert_not_called()

    def receipt(self, path, **changes):
        receipt = {'restauracao_isolada_confirmada': True,
                   'dados_conferem_com_snapshot_backup': True,
                   'tabelas_conferidas': len(self.tables),
                   'banco_isolado': 'sentinel_restorecheck_20261217_185606010571', **changes}
        path.with_suffix('.restauracao.json').write_text(json.dumps(receipt), encoding='utf-8')

    def test_registration_resume_validates_old_receipt_without_sql_password_or_new_restore(self):
        path = self.pair()
        self.receipt(path)
        with patch.object(module, 'assert_backup_directory'), patch('psycopg.connect') as connect, \
                patch.object(module, 'admin_password') as password, patch.object(module, 'invoke_pg') as tool:
            report = module.check_restore_receipt(path)
        self.assertTrue(report['recibo_restauracao_validado'])
        self.assertFalse(report['nova_restauracao_executada'])
        connect.assert_not_called()
        password.assert_not_called()
        tool.assert_not_called()

    def test_registration_resume_rejects_missing_mismatched_or_invalid_receipt(self):
        path = self.pair()
        with patch.object(module, 'assert_backup_directory'):
            with self.assertRaises(FileNotFoundError):
                module.check_restore_receipt(path)
            for changes in ({'tabelas_conferidas': True}, {'tabelas_conferidas': 9},
                            {'dump_sha256': '0' * 64}, {'banco_isolado': 'sentinel'},
                            {'dados_conferem_com_snapshot_backup': False}):
                self.receipt(path, **changes)
                with self.assertRaises(module.BackupError):
                    module.check_restore_receipt(path)

    def test_registration_resume_cli_never_calls_backup_or_restore(self):
        path = self.pair()
        self.receipt(path)
        with patch.object(module, 'runtime_guard'), patch.object(module, 'assert_backup_directory'), \
                patch.object(module, 'backup') as backup, patch.object(module, 'test_restore') as restore, \
                redirect_stdout(StringIO()) as output:
            self.assertEqual(module.main(['--check-restore-receipt', str(path)]), 0)
        backup.assert_not_called()
        restore.assert_not_called()
        self.assertTrue(json.loads(output.getvalue())['recibo_restauracao_validado'])

    @unittest.skipUnless(shutil.which('powershell.exe'), 'Windows PowerShell unavailable')
    def test_task_registration_stops_immediately_on_failure_with_no_raw_password_output(self):
        script = str(Path(module.__file__).with_name('install_postgresql_backup.ps1')).replace("'", "''")
        for mode in ('success', 'failure', 'empty'):
            with self.subTest(mode=mode):
                # Extract only the registration function; never execute installer top-level actions.
                probe = r'''
$ErrorActionPreference='Stop'
$tokens=$null; $errors=$null
$ast=[System.Management.Automation.Language.Parser]::ParseFile('__SCRIPT__',[ref]$tokens,[ref]$errors)
if ($errors.Count) { exit 1 }
$f=$ast.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Register-BackupTask'},$true)
. ([scriptblock]::Create($f.Extent.Text))
$global:calls=0
$global:explicitStop=$false
$global:canonicalUser=$false
function Register-ScheduledTask {
    [CmdletBinding()]
    param($TaskName,$Action,$Trigger,$Settings,$User,$Password,$RunLevel,$Description)
    $global:calls++
    $global:explicitStop=([string]$PSBoundParameters['ErrorAction'] -eq 'Stop')
    $global:canonicalUser=($User -eq 'DOMAIN\synthetic')
    if ('__MODE__' -eq 'failure') { throw 'SECRET_PRIVATE' }
    if ('__MODE__' -eq 'success') { [pscustomobject]@{TaskName=$TaskName} }
}
$secure=ConvertTo-SecureString 'SYNTHETIC_PASSWORD' -AsPlainText -Force
$credential=[PSCredential]::new('DOMAIN\synthetic',$secure)
$continued=$false
$caught=$false
$message=''
try {
    Register-BackupTask -TaskName 'SYNTHETIC' -Action @{} -Trigger @{} -Settings @{} -Credential $credential -UserName 'DOMAIN\synthetic'
    $continued=$true
} catch { $caught=$true; $message=$_.Exception.Message }
[ordered]@{continued=$continued;caught=$caught;calls=$global:calls;explicitStop=$global:explicitStop;canonicalUser=$global:canonicalUser;message=$message} | ConvertTo-Json -Compress
'''.replace('__SCRIPT__', script).replace('__MODE__', mode)
                result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', probe],
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn('SECRET_PRIVATE', result.stdout)
                self.assertNotIn('SYNTHETIC_PASSWORD', result.stdout)
                report = json.loads(result.stdout)
                self.assertEqual(report['calls'], 1)
                self.assertTrue(report['explicitStop'])
                self.assertTrue(report['canonicalUser'])
                self.assertEqual(report['continued'], mode == 'success')
                self.assertEqual(report['caught'], mode != 'success')


if __name__ == '__main__':
    unittest.main()
