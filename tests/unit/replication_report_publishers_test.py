import ast
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts.database import publish_replication_report as bridge
from services import replication_report_storage as storage
from services import replication_report_presentation as presentation
from services.replication_report_repository import ReplicationReportError
from tests.unit import replication_report_storage_test as fixtures
from tests.unit.replication_report_repository_test import sample


ROOT = Path(__file__).resolve().parents[2]


class ReplicationReportPublishersTest(unittest.TestCase):
    setUp = fixtures.ReplicationReportStorageTest.setUp
    configure = fixtures.ReplicationReportStorageTest.configure
    initialize = fixtures.ReplicationReportStorageTest.initialize

    def test_receipt_binds_source_paths_and_revision_without_payload_or_identity_export(self):
        self.initialize()
        receipt = bridge.prepare('publica', self.public)
        self.assertEqual(receipt['revision'], 1)
        self.assertNotIn('PRIVATE', json.dumps(receipt))
        self.assertNotIn(str(self.root), json.dumps(receipt))
        public = deepcopy(sample()['publica'])
        public['replicacao_ok'] = 0
        result = bridge.publish('publica', receipt, public, self.public)
        self.assertEqual(result.revision, 2)
        self.assertEqual(result.payload['local'], sample()['local'])
        self.assertEqual(result.payload['publica'], public)
        self.assertFalse(self.public.exists())

    def test_replayed_or_parallel_receipt_cannot_overwrite_newer_report(self):
        self.initialize()
        receipt = bridge.prepare('local')
        bridge.publish('local', receipt, sample()['local'])
        with self.assertRaises(ReplicationReportError):
            bridge.publish('local', receipt, sample()['local'])
        self.assertEqual(self.repo.read().revision, 2)

    def test_custom_path_wrong_source_bad_receipt_or_mode_change_is_blocked(self):
        self.initialize()
        with self.assertRaises(ReplicationReportError):
            bridge.prepare('publica', self.root / 'other.json')
        receipt = bridge.prepare('local')
        for key, value in (('version', True), ('revision', True), ('binding', 'different'),
                           ('source', 'publica'), ('extra', 'PRIVATE')):
            altered = {**receipt, key: value}
            with self.assertRaises(ReplicationReportError):
                bridge.publish('local', altered, sample()['local'])
        self.config.unlink()
        self.required.unlink()
        with self.assertRaises(ReplicationReportError):
            bridge.publish('local', receipt, sample()['local'])
        self.assertEqual(self.repo.read().revision, 1)

    def test_commit_failure_is_not_confirmed_and_no_json_is_written(self):
        self.initialize()
        receipt = bridge.prepare('publica')
        self.db.fail_commit = True
        with self.assertRaises(ReplicationReportError):
            bridge.publish('publica', receipt, sample()['publica'])
        self.db.fail_commit = False
        self.assertEqual(self.repo.read().revision, 1)
        self.assertFalse(self.public.exists())

    def test_cli_prepare_publish_unicode_and_failure_use_only_stdin_and_safe_stdout(self):
        self.initialize()
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(bridge.main(['--prepare', '--source', 'local']), 0)
        receipt = json.loads(output.getvalue())
        payload = sample()['local']
        payload['servidores'][0]['nome'] = 'PRIVATE_\u00e9'
        envelope = json.dumps({'receipt': receipt, 'payload': payload}, ensure_ascii=False).encode()
        stdin = io.TextIOWrapper(io.BytesIO(envelope), encoding='utf-8')
        with patch.object(bridge.sys, 'stdin', stdin), redirect_stdout(io.StringIO()) as result:
            self.assertEqual(bridge.main(['--publish', '--source', 'local']), 0)
        self.assertTrue(json.loads(result.getvalue())['publicacao_sql_confirmada'])
        self.assertNotIn('PRIVATE', result.getvalue())
        self.assertEqual(self.repo.read().payload['local'], payload)
        stdin = io.TextIOWrapper(io.BytesIO(envelope), encoding='utf-8')
        with patch.object(bridge.sys, 'stdin', stdin), redirect_stdout(io.StringIO()) as result:
            self.assertEqual(bridge.main(['--publish', '--source', 'local']), 1)
        self.assertFalse(json.loads(result.getvalue())['publicacao_sql_confirmada'])
        self.assertNotIn('PRIVATE', result.getvalue())

    def test_consolidated_primary_html_is_escaped_and_keeps_sections_and_errors(self):
        self.initialize()
        payload = sample()
        payload['local']['servidores'][0]['nome'] = '<script>bad()</script>'
        payload['local']['erros_operacionais'] = ['<img src=x onerror=bad()>']
        self.repo.save(payload, expected_revision=1)
        result = presentation.primary_report()
        self.assertTrue(result['available'])
        self.assertIn('Origem', result['html'])
        self.assertIn('Destino', result['html'])
        self.assertNotIn('<script>', result['html'])
        self.assertNotIn('<img', result['html'])
        self.assertIn('&lt;img', result['html'])
        self.assertEqual(result['operational_errors'], 1)
        self.assertEqual(result['status'], 'Erro / alerta')

    def test_consolidated_missing_or_partial_primary_never_claims_success(self):
        self.configure()
        for partial in (False, True):
            if partial:
                self.config.unlink()
            result = presentation.primary_report()
            self.assertFalse(result['available'])
            self.assertEqual(result['status'], 'Indisponivel')
            self.assertIn('Nenhuma ausencia de falhas confirmada', result['html'])

    def test_consolidated_legacy_helpers_are_unchanged_and_primary_never_reads_artifacts(self):
        tree = ast.parse((ROOT / 'executar_tudo.py').read_text(encoding='utf-8'))
        names = ('render_replicacao_card', '_carregar_replicacao_html')
        namespace = {}
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in names:
                exec(compile(ast.Module(body=[node], type_ignores=[]), '<isolated>', 'exec'), namespace)
        self.initialize()
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('No JSON')):
            for name in names:
                self.assertIn('PRIVATE_DC', namespace[name]())
        self.config.unlink()
        self.required.unlink()
        self.assertIsNone(presentation.primary_report())
        fragment = self.root / 'fragment.html'
        fragment.write_text('SYNTHETIC_LEGACY_FRAGMENT')
        namespace.update(Path=Path, REPLICACAO_HTML_FRAGMENT=fragment)
        self.assertIn('SYNTHETIC_LEGACY_FRAGMENT', namespace['render_replicacao_card']())
        self.assertEqual(namespace['_carregar_replicacao_html'](), 'SYNTHETIC_LEGACY_FRAGMENT')

    def test_primary_inconclusive_is_not_success_and_publication_time_is_not_invented(self):
        self.initialize()
        payload = sample()
        payload['local'] = {'servidores': [{'nome': 'PRIVATE', 'tipo': 'Origem'}]}
        payload['publica'] = None
        self.repo.save(payload, expected_revision=1)
        result = presentation.primary_report()
        self.assertEqual(result['status'], 'Inconclusivo')
        self.assertEqual(result['unknown'], 1)
        self.assertIn('Nao informado', result['html'])


if __name__ == '__main__':
    unittest.main()
