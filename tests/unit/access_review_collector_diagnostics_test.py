import io
import json
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from services.access_review_v1.collector_diagnostics import (
    CollectorOutput, TAIL_LIMIT, classify_output, launch_failure, save_diagnostic,
)
from services.access_review_v1.runner import _record_collector_diagnostic


class CollectorDiagnosticsTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('powershell.exe'), 'Requer Windows PowerShell')
    def test_real_powershell_to_python_chain_exposes_only_safe_error_fields(self):
        with tempfile.TemporaryDirectory(prefix='collector diagnostic ') as directory:
            root = Path(directory)
            child = root / 'child.py'
            child.write_text("raise ModuleNotFoundError(\"No module named 'playwright'\")", encoding='utf-8')
            script = root / 'entry.ps1'
            python_literal = sys.executable.replace("'", "''")
            child_literal = str(child).replace("'", "''")
            script.write_text(
                f"& '{python_literal}' '{child_literal}'\n"
                "if ($LASTEXITCODE -ne 0) { throw 'A coleta de evidencias falhou.' }\n",
                encoding='utf-8',
            )
            process = subprocess.Popen(
                ['powershell.exe', '-NoLogo', '-NoProfile', '-NonInteractive',
                 '-ExecutionPolicy', 'Bypass', '-File', str(script)],
                cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            capture = CollectorOutput(process)
            try:
                result = capture.finish(process.wait(timeout=20), wait_seconds=3)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
            self.assertNotEqual(result['returncode'], 0)
            self.assertEqual(result['code'], 'COLLECTOR_DEPENDENCY_MISSING')
            self.assertEqual(result['missing_module'], 'playwright')
            self.assertTrue(result['output_complete'])
            self.assertNotIn(str(root), json.dumps(result))

    def test_dependency_error_preserves_known_module_and_source_without_payload(self):
        diagnostic = classify_output(
            'File "C:/private/auditoria_linux_web.py", line 17, in <module>\n'
            "ModuleNotFoundError: No module named 'playwright'\n"
            'password=NEVER_STORE https://host/path?sig=NEVER_STORE'
        )
        self.assertEqual(diagnostic['code'], 'COLLECTOR_DEPENDENCY_MISSING')
        self.assertEqual(diagnostic['missing_module'], 'playwright')
        self.assertEqual(diagnostic['locations'], [{'file': 'auditoria_linux_web.py', 'line': 17}])
        self.assertNotIn('private', json.dumps(diagnostic))
        self.assertNotIn('NEVER_STORE', json.dumps(diagnostic))
        self.assertNotIn('https', json.dumps(diagnostic))

    def test_unrecognised_names_and_messages_are_not_persisted(self):
        diagnostic = classify_output(
            'File "C:/private/SECRET.py", line 12\n'
            "ModuleNotFoundError: No module named 'SECRET'"
        )
        self.assertEqual(diagnostic['missing_module'], 'NOT_CATALOGUED')
        self.assertNotIn('SECRET', json.dumps(diagnostic))
        self.assertEqual(diagnostic['locations'], [])

    def test_known_failure_categories(self):
        for text, code in (
            ('PermissionError: [WinError 5] Access is denied', 'ACCESS_DENIED'),
            ('FileNotFoundError: missing', 'INPUT_FILE_MISSING'),
            ('JSONDecodeError: unexpected', 'COLLECTOR_CONFIG_INVALID'),
            ('FALHA: Credenciais da area indisponiveis no cofre do Sentinel.', 'VAULT_UNAVAILABLE'),
            ("Executable doesn't exist", 'COLLECTOR_BROWSER_UNAVAILABLE'),
            ('net::ERR_CERT_AUTHORITY_INVALID at https://SECRET', 'COLLECTOR_CERTIFICATE_INVALID'),
            ('TimeoutError: credentials=SECRET', 'COLLECTION_TIMEOUT'),
            ('FALHA: A coleta de evidencias falhou. SECRET', 'COLLECTION_FAILED'),
        ):
            with self.subTest(code=code):
                result = classify_output(text)
                self.assertEqual(result['code'], code)
                self.assertNotIn('SECRET', json.dumps(result))

    def test_large_real_subprocess_does_not_deadlock_or_write_raw_output(self):
        process = subprocess.Popen(
            [sys.executable, '-c',
             'import sys; sys.stdout.write("SECRET"*200000); '
             'sys.stderr.write("PRIVATE"*200000 + "\\nPermissionError: denied"); '
             'sys.exit(1)'],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        capture = CollectorOutput(process)
        try:
            result = capture.finish(process.wait(timeout=15), wait_seconds=3)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        self.assertTrue(result['output_complete'])
        self.assertGreater(result['output_bytes']['stdout'], TAIL_LIMIT)
        self.assertGreater(result['output_bytes']['stderr'], TAIL_LIMIT)
        self.assertEqual(result['code'], 'ACCESS_DENIED')
        self.assertNotIn('SECRET', json.dumps(result))
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_stream_memory_is_bounded_and_success_does_not_report_failure(self):
        capture = CollectorOutput(SimpleNamespace(
            stdout=io.BytesIO(b'SECRET' * TAIL_LIMIT), stderr=io.BytesIO(b'')))
        for thread in capture._threads:
            thread.join(3)
        self.assertLessEqual(len(capture._tails['stdout']), TAIL_LIMIT)
        result = capture.finish(0)
        self.assertEqual(result['code'], 'COLLECTOR_EXIT_OK')
        self.assertNotIn('SECRET', json.dumps(result))

    def test_launch_error_does_not_store_exception_message(self):
        result = launch_failure(PermissionError(13, 'SECRET', 'PRIVATE'))
        self.assertEqual(result['code'], 'ACCESS_DENIED')
        self.assertNotIn('SECRET', json.dumps(result))
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_artifact_and_executor_log_use_only_structured_diagnostic(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            diagnostic = classify_output('PermissionError: PASSWORD=SECRET')
            diagnostic['returncode'] = 1
            with self.assertLogs('services.access_review_v1.runner', level='WARNING') as logs:
                filename = _record_collector_diagnostic(root, root, 'job-test', 'linux', 2, diagnostic)
            payload = (root / 'runtime' / filename).read_text(encoding='utf-8')
            self.assertEqual(json.loads(payload)['attempt'], 2)
            self.assertIn('ACCESS_DENIED', str(logs.output))
            self.assertNotIn('SECRET', payload + str(logs.output))

    def test_diagnostic_write_failure_does_not_break_collection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch('services.access_review_v1.runner.save_diagnostic', side_effect=PermissionError('SECRET')):
                with self.assertLogs('services.access_review_v1.runner', level='WARNING') as logs:
                    result = _record_collector_diagnostic(root, root, 'job-test', 'linux', 1,
                                                         launch_failure(FileNotFoundError()))
            self.assertIsNone(result)
            self.assertIn('COLLECTOR_DIAGNOSTIC_WRITE_FAILED', str(logs.output))
            self.assertNotIn('SECRET', str(logs.output))


if __name__ == '__main__':
    unittest.main()
