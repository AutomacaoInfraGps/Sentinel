from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from alertad_v2.instance import instance_lock


class InstanceTests(unittest.TestCase):
    def test_other_process_cannot_own_same_state_and_exit_releases_lock(self):
        code = '''
import sys
sys.path.insert(0,sys.argv[1])
from alertad_v2.instance import instance_lock,InstanceAlreadyRunning
try:
    with instance_lock(sys.argv[2]):
        pass
except InstanceAlreadyRunning:
    raise SystemExit(17)
'''
        source_root = str(Path(__file__).resolve().parents[1] / 'src')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'instance.lock'
            with instance_lock(path):
                result = subprocess.run([sys.executable, '-B', '-c', code, source_root, str(path)],
                                        capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 17, result.stderr)
            result = subprocess.run([sys.executable, '-B', '-c', code, source_root, str(path)],
                                    capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
