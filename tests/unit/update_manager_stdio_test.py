import ast
import io
import logging
from pathlib import Path
from types import SimpleNamespace
import unittest


ROOT = Path(__file__).resolve().parents[2]


class UpdateManagerStdioTest(unittest.TestCase):
    def configure(self, stdout, stderr, platform='win32'):
        tree = ast.parse((ROOT / 'gerenciador_atualizacoes.py').read_text(encoding='utf-8-sig'))
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                        and node.name == '_configure_stdio')
        system = SimpleNamespace(stdout=stdout, stderr=stderr, platform=platform)
        namespace = {'sys': system}
        exec(compile(ast.Module(body=[function], type_ignores=[]), '<stdio>', 'exec'), namespace)
        namespace['_configure_stdio']()
        return system

    def test_existing_logging_handler_keeps_working(self):
        stdout = io.TextIOWrapper(io.BytesIO(), encoding='ascii')
        stderr = io.TextIOWrapper(io.BytesIO(), encoding='ascii')
        self.addCleanup(stdout.close)
        self.addCleanup(stderr.close)
        handler = logging.StreamHandler(stderr)
        self.addCleanup(handler.close)
        system = self.configure(stdout, stderr)
        self.assertIs(system.stdout, stdout)
        self.assertIs(system.stderr, stderr)
        self.assertEqual(stderr.encoding, 'utf-8')
        handler.emit(logging.LogRecord('test', logging.INFO, '', 0, 'monitor ok', (), None))
        self.assertEqual(stderr.buffer.getvalue().decode('utf-8').splitlines(), ['monitor ok'])

    def test_captured_and_closed_streams_are_supported(self):
        captured = io.StringIO()
        closed = io.TextIOWrapper(io.BytesIO())
        closed.close()
        system = self.configure(captured, closed)
        self.assertIs(system.stdout, captured)
        self.assertIs(system.stderr, closed)

    def test_non_windows_streams_are_not_reconfigured(self):
        stream = io.TextIOWrapper(io.BytesIO(), encoding='ascii')
        self.addCleanup(stream.close)
        self.configure(stream, stream, platform='linux')
        self.assertEqual(stream.encoding, 'ascii')


if __name__ == '__main__':
    unittest.main()
