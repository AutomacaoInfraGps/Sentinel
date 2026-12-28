import json
from pathlib import Path
import subprocess
import unittest

from scripts.database import audit_alertad_v1_deployment as audit


class DeploymentTests(unittest.TestCase):
    def test_windows_quoting_roundtrip(self):
        cases = [[], ['worker', 'C:\\space dir\\a.db', '--settings', 'C:\\s.json'],
                 ['', 'a"b', 'C:\\trailing slash\\', 'a\\"b', 'a\t b']]
        for tokens in cases:
            with self.subTest(tokens=tokens):
                self.assertEqual(audit.split_command(subprocess.list2cmdline(tokens)), tokens)

    def test_rejects_ambiguous_and_nonliteral_values(self):
        self.assertIsNone(audit.option(['--settings','a','--settings','b'], '--settings'))
        for path in ('relative.db', r'\\server\share\a.db', r'C:\$folder\x', r'C:\%TEMP%\x'):
            self.assertIsNone(audit.canonical(path))
        with self.assertRaises(ValueError):
            audit.split_command('"open quote')

    def test_worker_differences_and_no_secret_values_exported(self):
        package = r'C:\ProgramData\Sentinel\AlertAD'
        database = r'C:\ProgramData\Sentinel\AlertAD\data\alertad.db'
        secret = 'DO_NOT_EXPORT_ACCOUNT_OR_TOKEN'
        reads = []
        def read(path):
            reads.append(str(path))
            name = str(path).replace('\\','/').split('/')[-1]
            if name == 'settings.json':
                return json.dumps({'value':secret}).encode()
            if name == 'worker.py':
                return b'old worker'
            return (audit.ROOT/'services'/'alertad_v1'/'src'/'alertad'/name).read_bytes()
        command = subprocess.list2cmdline([r'C:\old\.venv\Scripts\python.exe',
            package+r'\alertad.py','worker',database,'--settings',r'C:\settings.json',
            '--env-file',r'C:\Graph-secret.env','--sentinel-environment',r'C:\environment.json'])
        result=audit.report({'tasks':[{'enabled':True,'running':True,
            'account_matches_console':False,'actions':[command]}],
            'processes':[command],'process_query_ok':True},database,
            read=read,present=lambda path:True)
        row=result['processos_python_v1'][0]
        self.assertTrue(row['database_confere_com_configuracao_web'])
        self.assertFalse(row['instalacao_embutida_no_repositorio'])
        self.assertEqual((row['modulos_comparados'],row['modulos_iguais_ao_repositorio']),(6,5))
        self.assertTrue(row['configuracao_worker_json_objeto'])
        self.assertFalse(result['tarefas_v1'][0]['account_matches_console'])
        encoded=json.dumps(result)
        for private in (secret,'Graph-secret','ProgramData','python.exe'):
            self.assertNotIn(private,encoded)
        self.assertFalse(any(path.endswith(('Graph-secret.env','environment.json')) for path in reads))

    def test_wrapper_default_and_unknown_commands_are_not_executed(self):
        command=r'powershell.exe -File "C:\AlertAD\scripts\run_worker.ps1" -Database "C:\data.db" -Settings "C:\settings.json" -Once'
        result=audit.inspect_command(command,r'C:\different.db',read=lambda path:b'{}',present=lambda path:False)
        self.assertEqual(result['entrada'],'wrapper_padrao')
        self.assertTrue(result['once_declarado'])
        self.assertFalse(result['database_confere_com_configuracao_web'])
        self.assertFalse(result['arquivos_declarados']['configuracao_worker']['arquivo_presente'])
        unknown=audit.inspect_command(r'cmd.exe /c "C:\custom.cmd"',None)
        self.assertFalse(unknown['comando_worker_reconhecido'])
        self.assertIsNone(unknown['database_confere_com_configuracao_web'])

    def test_query_failure_and_inventory_bounds(self):
        result=audit.report({'tasks':[],'processes':[],'process_query_ok':False},None)
        self.assertFalse(result['consulta_processos_confirmada'])
        with self.assertRaises(ValueError):
            audit.report({'tasks':[{}]*101,'processes':[]},None)


if __name__=='__main__':
    unittest.main()
