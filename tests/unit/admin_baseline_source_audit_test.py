import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import audit_admin_baseline_source as audit
from tests.unit.admin_baseline_repository_test import sample


class AdminBaselineSourceAuditTest(unittest.TestCase):
    def test_summary_preserves_counts_without_exporting_names_or_using_sql(self):
        with patch('services.operational_postgres.connect_collector') as connect, \
                patch('core.secret_store.JsonSecretStore', side_effect=AssertionError('No vault')):
            report = audit.simulate(json.dumps(sample()).encode())
        connect.assert_not_called()
        self.assertEqual(report['dispositivos'], 4)
        self.assertEqual(report['contas_aprovadas_por_dispositivo'], 5)
        self.assertEqual(report['dispositivos_com_lista_vazia'], 1)
        self.assertFalse(report['observacoes_usadas_para_aprovar'])
        for value in ('DEVICE_PRIVATE', 'device_private', 'DOMAIN', 'Admin'):
            self.assertNotIn(value, json.dumps(report))

    def test_duplicate_keys_and_invalid_lists_are_not_silently_dropped(self):
        for raw in (b'{"D":[],"D":["admin"]}', b'{"D":["a","a"]}',
                    b'{"D":{"admins":["observed"]}}', b'[]', b'bad'):
            with self.assertRaises(Exception):
                audit.simulate(raw)

    def test_empty_source_needs_explicit_approval_and_digest_preserves_list_order(self):
        with self.assertRaises(Exception):
            audit.simulate(b'{}')
        self.assertEqual(audit.simulate(b'{}', allow_empty=True)['dispositivos'], 0)
        first = audit.simulate(b'{"D":["A","a"]}')
        second = audit.simulate(b'{"D":["a","A"]}')
        self.assertNotEqual(first['digest_carga'], second['digest_carga'])

    def test_default_uses_only_configured_file_and_never_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline = root / 'configured.json'
            baseline.write_text(json.dumps(sample()))
            (root / 'environment.json').write_text(json.dumps({
                'fortianalyzer': {'admin_baseline_file': 'configured.json'}}))
            original = baseline.read_bytes()
            with patch.object(audit, 'ROOT', root), patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(audit.main([]), 0)
            self.assertEqual(baseline.read_bytes(), original)
            self.assertNotIn(str(root), output.getvalue())
            self.assertNotIn('PRIVATE', output.getvalue())

    def test_missing_or_invalid_configuration_is_sanitized_not_an_empty_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for environment in ({'fortianalyzer': {'admin_baseline_file': 'PRIVATE_MISSING.json'}},
                                {'fortianalyzer': []}, {'fortianalyzer': {'admin_baseline_file': ''}}):
                (root / 'environment.json').write_text(json.dumps(environment))
                with patch.object(audit, 'ROOT', root), patch('sys.stdout', new_callable=io.StringIO) as output:
                    self.assertEqual(audit.main([]), 1)
                result = json.loads(output.getvalue())
                self.assertEqual(result['modo'], 'simulacao_nao_confirmada')
                self.assertNotIn('dispositivos', result)
                self.assertNotIn('PRIVATE', output.getvalue())

    def test_explicit_source_does_not_load_environment_or_observation_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'baseline.json'
            source.write_text(json.dumps(sample()))
            with patch.object(audit, 'configured_source', side_effect=AssertionError('No environment')), \
                    patch('sys.stdout', new_callable=io.StringIO):
                self.assertEqual(audit.main(['--source', str(source)]), 0)


if __name__ == '__main__':
    unittest.main()
