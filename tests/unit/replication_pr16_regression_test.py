"""Exercise the standalone distribution without connecting to AD or PostgreSQL."""

from contextlib import redirect_stdout
import io
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from tools.manual import build_replication_rigel_package as builder


class ReplicationPr16RegressionTest(unittest.TestCase):
    def test_extracted_package_tests_and_preview_need_no_installed_sentinel(self):
        with TemporaryDirectory(dir=builder.ROOT/'output') as temporary:
            output = Path(temporary)
            with redirect_stdout(io.StringIO()):
                builder.build(output)
            with ZipFile(output/'Sentinel-Replicacao-Rigel.zip') as archive:
                self.assertFalse(any('.credentials' in name or name.endswith('.dump') for name in archive.namelist()))
                archive.extractall(output/'extracted')
            root = output/'extracted/Sentinel-Replicacao-Rigel'
            code = '''
import json
from unittest.mock import patch
from scripts.replicacao.validate_rigel import check_manifest, run_tests
from scripts.replicacao.preview_report import create_app
from pathlib import Path
assert check_manifest(Path.cwd())['state']=='passed'
with patch('scripts.replicacao.preview_report.collect', side_effect=AssertionError('HTTP must not collect')):
 client=create_app().test_client()
 assert client.get('/replicacao').status_code==200
 assert client.post('/replicacao').status_code==200
result=run_tests()
print(json.dumps(result))
assert result['state']=='passed',result
'''
            result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code],
                cwd=root, capture_output=True, text=True, errors='replace', timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout+result.stderr)


if __name__ == '__main__':
    unittest.main()
