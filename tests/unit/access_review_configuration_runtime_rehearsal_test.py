import ast
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts.database import rehearse_access_review_configuration_consumers as rehearsal
from services import access_review_configuration_repository as repository
from tests.unit.access_review_configuration_consumers_test import Model

ROOT=Path(__file__).resolve().parents[2]
SCRIPT=ROOT/'scripts/database/rehearse_access_review_configuration_consumers.ps1'


class RuntimeRehearsalTest(unittest.TestCase):
    def test_actual_exercise_uses_readers_and_immutable_execution_state(self):
        model=Model()
        repo=repository.AccessReviewConfigurationRepository(connection_factory=model.connection)
        with TemporaryDirectory(dir=ROOT) as folder:
            result=rehearsal.exercise(repo,Path(folder).resolve())
        self.assertTrue(result['alteracao_do_cadastro_nao_muda_execucao_anterior'])
        self.assertTrue(result['retry_e_remontagem_preservam_configuracao_original'])
        self.assertTrue(result['falha_sql_sem_fallback_conferida'])
        self.assertEqual(model.row[1],2)
        self.assertEqual(len(model.executions),2)
        self.assertNotIn('synthetic.invalid',json.dumps(result))

    def test_real_database_factory_rejects_production_and_cli_sanitizes_failure(self):
        with self.assertRaises(repository.ConfigurationStoreError):rehearsal.committed_repository('sentinel')
        with patch('scripts.database.postgresql_backup.runtime_guard',side_effect=RuntimeError('PRIVATE')), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(rehearsal.main(['--database','sentinel']),1)
        self.assertNotIn('PRIVATE',output.getvalue())
        self.assertFalse(json.loads(output.getvalue())['backend_producao_alterado'])

    def test_concurrent_probe_waits_at_insert_not_before_first_read(self):
        class Cursor:
            def execute(self,query,params=None,**kwargs):return query
        driver=SimpleNamespace(Cursor=Cursor,connect=Mock())
        barrier=Mock()
        database='sentinel_access_review_config_rehearsal_20261222_162523_031'
        with patch.dict('sys.modules',psycopg=driver), \
                patch('scripts.database.postgresql_backup.runtime_guard'), \
                patch('services.operational_postgres_credentials.read_collector_password',return_value='PRIVATE_SQL_PASSWORD'):
            repo=rehearsal.committed_repository(database,pin_barrier=barrier)
            repo.factory(read_only=False)
        cursor=driver.connect.call_args.kwargs['cursor_factory']()
        cursor.execute(repository.EXECUTION_READ_SQL,('synthetic',))
        barrier.wait.assert_not_called()
        cursor.execute('INSERT INTO operacional.access_review_execution_configuration (execution_id) VALUES (%s)',('synthetic',))
        barrier.wait.assert_called_once_with(timeout=15)
        self.assertEqual(driver.connect.call_args.kwargs['dbname'],database)
        self.assertIs(driver.connect.call_args.kwargs['autocommit'],False)

    def test_runner_pins_before_settings_and_preserves_artifact_root_for_diagnostics(self):
        tree=ast.parse((ROOT/'services/access_review_v1/runner.py').read_text(encoding='utf-8'))
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_run_access_review')
        calls=[n for n in ast.walk(node) if isinstance(n,ast.Call)]
        pin=next(n for n in calls if isinstance(n.func,ast.Attribute) and n.func.attr=='prepare' and
                 isinstance(n.func.value,ast.Name) and n.func.value.id=='configurations')
        load=next(n for n in calls if isinstance(n.func,ast.Name) and n.func.id=='load_settings')
        self.assertLess(pin.lineno,load.lineno)
        configured=next(n for n in calls if isinstance(n.func,ast.Name) and n.func.id=='configuration_issues' and n.keywords)
        self.assertEqual(configured.args[0].id,'root')
        self.assertEqual(configured.keywords[0].arg,'configuration_root')

    @unittest.skipUnless(shutil.which('powershell.exe'),'Windows PowerShell required')
    def test_powershell_parser_plan_and_host_guard(self):
        def run(*args,cwd=None):
            return subprocess.run(['powershell.exe','-NoProfile','-NonInteractive',*args],cwd=cwd,
                env=dict(os.environ,COMPUTERNAME='NOT_RIGEL'),capture_output=True,timeout=20)
        path=str(SCRIPT).replace("'","''")
        parsed=run('-Command',"$e=$null;$t=$null;[System.Management.Automation.Language.Parser]::ParseFile('"+
                   path+"',[ref]$t,[ref]$e)|Out-Null;if($e.Count){exit 1}")
        self.assertEqual(parsed.returncode,0,parsed.stderr.decode(errors='replace'))
        with TemporaryDirectory(dir=ROOT) as directory:
            planned=run('-File',str(SCRIPT),'-SomentePlano',cwd=directory)
            self.assertEqual(planned.returncode,0,planned.stderr.decode(errors='replace'))
            blocked=run('-File',str(SCRIPT),cwd=directory)
            self.assertNotEqual(blocked.returncode,0)
            self.assertEqual(list(Path(directory).iterdir()),[])


if __name__=='__main__':unittest.main()
