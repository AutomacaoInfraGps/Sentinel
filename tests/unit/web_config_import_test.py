"""Importacao real em processo separado, sem inventario ou servicos de producao."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


class WebConfigImportTest(unittest.TestCase):
    def test_import_registers_application_and_access_review_routes(self):
        root = Path(__file__).resolve().parents[2]
        script = textwrap.dedent('''
            import os
            from pathlib import Path
            from unittest.mock import patch

            sandbox = Path.cwd()
            with patch('core.environment_loader.load_environment_file', return_value={}):
                import config
            config.PROJECT_ROOT = sandbox
            config.ENV_CONFIG = {}

            import services.access_review_v1.settings as settings
            settings.DATA_ROOT = sandbox / 'access_review'

            with patch('utils_paths.get_base_dir', return_value=sandbox), \\
                 patch('threading.Thread.start', side_effect=AssertionError('Thread durante importacao')), \\
                 patch('socket.socket.connect', side_effect=AssertionError('Rede durante importacao')), \\
                 patch('subprocess.check_call', side_effect=AssertionError('Instalacao durante importacao')):
                import web_config

            from flask import Flask
            assert isinstance(web_config.app, Flask)
            routes = {rule.rule for rule in web_config.app.url_map.iter_rules()}
            assert '/api/revisao-acessos/executions' in routes
            response = web_config.app.test_client().get('/healthz')
            assert response.status_code == 200
            assert response.get_json() == {'status': 'ok'}
        ''')
        with tempfile.TemporaryDirectory(prefix='sentinel-import-') as directory:
            env = dict(os.environ, PYTHONPATH=str(root), PYTHONIOENCODING='utf-8',
                       PYTHONDONTWRITEBYTECODE='1', AUTOMACAO_PUBLIC_BASE=directory,
                       SECRET_KEY='sentinel-import-test-only', SENTINEL_SOFIA_ENABLED='false')
            result = subprocess.run(
                [sys.executable, '-B', '-c', script], cwd=directory, env=env,
                capture_output=True, text=True, encoding='utf-8', timeout=60,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
