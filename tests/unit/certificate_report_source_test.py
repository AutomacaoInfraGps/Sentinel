from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import audit_certificate_report_source as audit
from services.certificate_report_repository import CertificateReportError
from tests.unit.certificate_report_repository_test import sample


class CertificateReportSourceTest(unittest.TestCase):
    def run_cli(self, path, *args):
        output = StringIO()
        with redirect_stdout(output):
            status = audit.main(['--source', str(path), *args])
        return status, json.loads(output.getvalue())

    def test_simulation_preserves_envelope_order_and_only_reports_counts(self):
        result = audit.simulate(json.dumps(sample()).encode())
        self.assertEqual(result['registros'], 2)
        self.assertEqual(result['formato'], 'lista')
        self.assertFalse(result['postgresql_acessado'])
        self.assertFalse(result['cofre_acessado'])
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertNotIn('CN=', json.dumps(result))
        self.assertEqual(audit.simulate(json.dumps(sample()[0]).encode())['formato'], 'objeto_unico')

    def test_digest_ignores_object_key_order_but_keeps_array_order_and_aliases(self):
        first = audit.simulate(json.dumps(sample()).encode())['digest_carga']
        self.assertEqual(first, audit.simulate(json.dumps(sample(), sort_keys=True, indent=2).encode())['digest_carga'])
        self.assertNotEqual(first, audit.simulate(json.dumps(list(reversed(sample()))).encode())['digest_carga'])

    def test_empty_source_needs_explicit_confirmation_and_missing_is_not_empty(self):
        with self.assertRaises(CertificateReportError):
            audit.simulate(b'[]')
        self.assertEqual(audit.simulate(b'[]', allow_empty=True)['registros'], 0)
        with tempfile.TemporaryDirectory() as directory:
            status, report = self.run_cli(Path(directory) / 'missing', '--allow-empty')
        self.assertEqual(status, 1)
        self.assertEqual(report['etapa'], 'leitura_origem')

    def test_invalid_duplicate_keys_and_sensitive_fields_fail_without_export(self):
        for raw in (b'bad', b'{"subject":"a","subject":"b"}', b'{"pfx":"PRIVATE"}',
                    b'{"subject":{"password":"PRIVATE"}}', b'[null]', b'{"notAfter":null,"NotAfter":1}'):
            with self.assertRaises(CertificateReportError):
                audit.simulate(raw)

    def test_cli_changes_no_files_and_never_opens_sql_or_vault(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'source.json'
            raw = b'\xef\xbb\xbf' + json.dumps(sample()).encode()
            path.write_bytes(raw)
            with patch('services.operational_postgres.connect_collector') as connect, \
                    patch('core.secret_store.JsonSecretStore') as vault:
                status, report = self.run_cli(path)
            self.assertEqual(status, 0)
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(list(Path(directory).iterdir()), [path])
            self.assertNotIn(str(path), json.dumps(report))
            connect.assert_not_called()
            vault.assert_not_called()

    def test_changed_source_during_simulation_is_not_confirmed(self):
        with patch.object(Path, 'read_bytes', side_effect=[json.dumps(sample()).encode(), b'[]']):
            status, report = self.run_cli(Path('synthetic'))
        self.assertEqual(status, 1)
        self.assertEqual(report['etapa'], 'conferencia_origem')
        self.assertEqual(report['codigo'], 'conflito')
        self.assertNotIn('PRIVATE', json.dumps(report))


if __name__ == '__main__':
    unittest.main()
