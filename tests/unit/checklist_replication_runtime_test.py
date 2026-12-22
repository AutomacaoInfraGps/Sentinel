import ast
from contextlib import redirect_stdout
import html
import io
import logging
from pathlib import Path
import re
import types
import unittest
from unittest.mock import patch

from services import replication_report_presentation as presentation

ROOT = Path(__file__).resolve().parents[2]


class ChecklistReplicationRuntimeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tree = ast.parse((ROOT/'executar_tudo.py').read_text(encoding='utf-8'))

    def metrics(self, primary, legacy=''):
        nodes = []
        for node in self.tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t,ast.Name) and t.id in {'replication_errors_list', 'rep_alerts'} for t in node.targets):
                nodes.append(node)
            elif isinstance(node, ast.If) and isinstance(node.test,ast.Compare) and isinstance(node.test.left,ast.Name) and node.test.left.id=='rep_primary_report':
                if any(isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='rep_fail' for t in n.targets) for n in ast.walk(node)):
                    nodes.append(node)
        namespace = {'rep_primary_report':primary, 'rep_html':legacy, 're':re, 'html':html}
        with redirect_stdout(io.StringIO()):
            exec(compile(ast.Module(body=nodes,type_ignores=[]), '<checklist-metrics>', 'exec'), namespace)
        return namespace

    def test_primary_sql_errors_have_defined_list_and_keep_counts(self):
        primary = {'ok':32, 'problem':3, 'controllers':35, 'status':'Erro / alerta',
                   'errors':['58 - SYNTHETIC-A.local','58 - SYNTHETIC-B.local','58 - SYNTHETIC-C.local']}
        namespace = self.metrics(primary)
        self.assertEqual(namespace['replication_errors_list'], primary['errors'])
        self.assertEqual((namespace['rep_ok'], namespace['rep_fail'], namespace['rep_total']), (32,3,35))

    def test_sql_unavailable_does_not_parse_old_html_or_assert_healthy(self):
        primary = {'ok':0,'problem':0,'controllers':0,'status':'Indisponivel','errors':[]}
        namespace = self.metrics(primary, '<tr><td>PRIVATE-OLD</td><td>0</td><td>1/1</td><td>0</td></tr>')
        self.assertEqual(namespace['replication_errors_list'], [])
        self.assertEqual(namespace['rep_status_display'], 'Indisponivel')

    def test_operational_errors_count_as_alerts_without_reclassifying_controllers(self):
        primary = {'ok':33, 'problem':0, 'controllers':33, 'status':'Erro / alerta',
                   'errors':['58 - SYNTHETIC-A.local', '1722 - SYNTHETIC-B.local']}
        namespace = self.metrics(primary)
        self.assertEqual(namespace['rep_alerts'], 2)
        self.assertEqual((namespace['rep_ok'], namespace['rep_fail'], namespace['rep_total']), (33,0,33))

    def test_legacy_alerts_are_not_counted_twice(self):
        namespace = self.metrics(None, '58 - SYNTHETIC-A.local')
        self.assertEqual(namespace['rep_alerts'], 1)

    def test_legacy_html_remains_supported(self):
        namespace = self.metrics(None, '58 - SYNTHETIC-A.local')
        self.assertEqual(namespace['replication_errors_list'], ['SYNTHETIC-A.local'])
        self.assertEqual(namespace['rep_fail'], 1)

    def test_both_checklist_fragments_escape_error_text(self):
        fragments = [node.value for node in ast.walk(self.tree) if isinstance(node,ast.FormattedValue) and isinstance(node.value,ast.IfExp)
                     and any(isinstance(n,ast.Name) and n.id=='replication_errors_list' for n in ast.walk(node.value))]
        self.assertEqual(len(fragments), 2)
        for fragment in fragments:
            result = eval(compile(ast.Expression(fragment), '<checklist-error-fragment>', 'eval'),
                          {'replication_errors_list':['<script>SYNTHETIC</script>'], 'html':html})
            self.assertNotIn('<script>', result)
            self.assertIn('&lt;script&gt;', result)

    def test_primary_presentation_preserves_sql_error_evidence(self):
        view = {'rows':[], 'errors':['58 - SYNTHETIC.local'], 'problem':1,'unknown':0,
                'ok':0,'controllers':1,'timestamp':'2026-12-22T10:00:00'}
        with patch.object(presentation.storage, 'enabled', return_value=True), \
                patch.object(presentation.storage, 'selected_payload', return_value={}), \
                patch.object(presentation, 'build_replication_view', return_value=view):
            report = presentation.primary_report()
        self.assertEqual(report['errors'], view['errors'])
        self.assertEqual(report['operational_errors'], 1)

    def test_utf8_configuration_keeps_existing_logging_handler_alive(self):
        node = next(n for n in self.tree.body if isinstance(n,ast.FunctionDef) and n.name=='_configure_utf8_streams')
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding='ascii', write_through=True)
        output = types.SimpleNamespace(stdout=stream, stderr=stream)
        logger = logging.Logger('synthetic-checklist')
        handler = logging.StreamHandler(stream); logger.addHandler(handler)
        namespace = {'sys':output}
        exec(compile(ast.Module(body=[node],type_ignores=[]), '<checklist-streams>', 'exec'), namespace)
        namespace['_configure_utf8_streams']()
        self.assertIs(handler.stream, stream)
        self.assertIs(output.stderr, stream)
        logger.warning('Conexão sintética')
        stream.flush()
        self.assertIn('Conexão sintética', raw.getvalue().decode('utf-8'))
        stream.close()


if __name__ == '__main__':
    unittest.main()
