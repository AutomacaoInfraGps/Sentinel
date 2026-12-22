from contextlib import redirect_stdout
import io
import json
from types import SimpleNamespace
import sys
import shutil
import subprocess
import tempfile
from pathlib import Path
import unittest
from unittest.mock import MagicMock, Mock, patch

from scripts.database import diagnose_web_performance as probe


class WebPerformanceDiagnosticTest(unittest.TestCase):
    def connection(self, *, wrong_identity=False):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [('WRONG' if wrong_identity else 'sentinel','sentinel_collector',5433),(1,)]
        return connection

    def test_sql_samples_are_readonly_rollback_close_and_never_export_secret(self):
        connections = [self.connection() for _ in range(3)]
        connect = Mock(side_effect=connections)
        with patch.dict(sys.modules, {'psycopg':SimpleNamespace(connect=connect)}), \
                patch('services.operational_postgres_credentials.read_collector_password', return_value='PRIVATE_SECRET'):
            result = probe.sql_samples()
        self.assertEqual(len(result),3)
        self.assertNotIn('PRIVATE_SECRET', json.dumps(result))
        for args in connect.call_args_list:
            self.assertEqual(args.kwargs['port'],5433)
            self.assertEqual(args.kwargs['dbname'],'sentinel')
            self.assertIn('default_transaction_read_only=on',args.kwargs['options'])
        for connection in connections:
            connection.rollback.assert_called_once_with()
            connection.close.assert_called_once_with()
            queries = [call.args[0] for call in connection.cursor.return_value.__enter__.return_value.execute.call_args_list]
            self.assertEqual(queries,['SELECT current_database(), current_user, inet_server_port()','SELECT 1'])

    def test_failed_identity_still_closes_and_rolls_back_connection(self):
        connection = self.connection(wrong_identity=True)
        with patch.dict(sys.modules, {'psycopg':SimpleNamespace(connect=Mock(return_value=connection))}), \
                patch('services.operational_postgres_credentials.read_collector_password', return_value='PRIVATE_SECRET'):
            with self.assertRaises(Exception): probe.sql_samples()
        connection.rollback.assert_called_once_with()
        connection.close.assert_called_once_with()

    def test_profile_exports_names_and_counts_without_locals_or_absolute_paths(self):
        namespace = {}
        exec(compile("def run():\n    value='PRIVATE_SECRET'\n    return 3\n",
                     'C:\\Users\\PRIVATE_USER\\synthetic_profile.py','exec'),namespace)
        result = probe.profile_call(namespace['run'])
        self.assertEqual(result['registros'],3)
        self.assertNotIn('PRIVATE',json.dumps(result))
        self.assertTrue(result['funcoes_por_tempo_proprio'])

    def test_non_rigel_guard_prevents_all_sections(self):
        output = io.StringIO()
        with patch('scripts.database.postgresql_backup.runtime_guard', side_effect=RuntimeError('PRIVATE')), \
                patch.object(probe, 'sql_samples') as sql, redirect_stdout(output):
            self.assertEqual(probe.main(),1)
        sql.assert_not_called()
        self.assertNotIn('PRIVATE',output.getvalue())

    def test_partial_failure_is_sanitized_and_keeps_other_measurements(self):
        output = io.StringIO()
        with patch('scripts.database.postgresql_backup.runtime_guard'), \
                patch.object(probe, 'windows_load', return_value={'cpu_pct':20}), \
                patch.object(probe, 'sql_samples', side_effect=RuntimeError('PRIVATE_PASSWORD')), \
                patch.object(probe, 'server_projection', return_value={'registros':77}), \
                patch.object(probe, 'ap_projection', return_value={'registros':216}), redirect_stdout(output):
            self.assertEqual(probe.main(),0)
        report = json.loads(output.getvalue())
        self.assertFalse(report['sql']['confirmado'])
        self.assertTrue(report['projecao_servidores']['confirmado'])
        self.assertTrue(report['projecao_aps']['confirmado'])
        self.assertFalse(report['gravacoes_sql_executadas'])
        self.assertNotIn('PRIVATE',output.getvalue())

    def test_windows_counter_failure_does_not_export_stderr(self):
        with patch.object(probe.subprocess,'run', return_value=SimpleNamespace(returncode=1,stderr='PRIVATE')):
            with self.assertRaisesRegex(RuntimeError, '^Local counters unavailable$'): probe.windows_load()

    def test_ap_profile_uses_sql_rows_and_reader_without_querying_controller(self):
        from services import unifi_observation_storage as storage
        from services import ap_reader
        snapshot = SimpleNamespace(payload={'controller':{'ip':'192.0.2.1','porta':8443},
            'aps':[{'site_id':'synthetic-site','mac':'00:11:22:33:44:55'}]})
        repo = Mock(); repo.read_projection.return_value = (snapshot,{'synthetic-site':'REG_SYNTHETIC'})
        with patch.object(storage,'enabled',return_value=True), \
                patch('services.unifi_observation_repository.UniFiObservationRepository',return_value=repo), \
                patch.object(ap_reader,'project_records',return_value=[{}]) as project:
            result = probe.ap_projection()
        self.assertEqual(result['registros'],1)
        project.assert_called_once()
        self.assertEqual(project.call_args.kwargs['audit_surface'],'notificacoes')
        self.assertNotIn('00:11:22',json.dumps(result))

    def test_server_profile_only_projects_existing_sql_evidence(self):
        from services import server_observation_storage as storage
        from services import server_connectivity
        from services.server_observation_repository import ObservationSnapshot
        from tests.unit.server_observation_repository_test import TARGET, SECOND, payload
        repo = Mock(); repo.read_bound.return_value = (ObservationSnapshot(1,payload()),9,[TARGET,SECOND])
        with patch.object(storage,'enabled',return_value=True), \
                patch.object(storage,'ServerObservationRepository',return_value=repo), \
                patch('services.server_observation_repository.ServerObservationRepository',return_value=repo), \
                patch.object(server_connectivity,'collect',side_effect=AssertionError('No collection')) as collect:
            result = probe.server_projection()
        self.assertEqual(result['registros'],2)
        collect.assert_not_called()
        self.assertNotIn(TARGET[2],json.dumps(result))

    @unittest.skipUnless(shutil.which('powershell.exe'), 'Windows PowerShell required')
    def test_windows_counter_script_parses_without_running_queries(self):
        script = next(item for item in probe.windows_load.__code__.co_consts if isinstance(item,str) and 'Get-CimInstance' in item)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'readonly-counters.ps1'
            path.write_text(script,encoding='utf-8-sig')
            escaped = str(path).replace("'","''")
            result = subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',
                "$e=$null;$t=$null;[System.Management.Automation.Language.Parser]::ParseFile('"+
                escaped+"',[ref]$t,[ref]$e)|Out-Null;if($e.Count){exit 1}"],capture_output=True,timeout=20)
        self.assertEqual(result.returncode,0,result.stderr)


if __name__ == '__main__':
    unittest.main()
