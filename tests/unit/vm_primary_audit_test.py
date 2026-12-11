"""Primary VM readiness uses SQL marker telemetry, never the retired JSON."""

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.database import audit_readers as audit
from scripts.database import audit_vm_catalog_reader as cli
from services import vm_catalog_reader as reader
from services import vm_storage


class VMPrimaryAuditTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.status = root / 'status.json'
        self.enterContext(patch.object(reader, 'STATUS_PATH', self.status))
        self.enterContext(patch.object(reader, 'allowed_runtime', return_value=True))
        self.enterContext(patch.object(vm_storage, 'enabled', return_value=True))
        self.repo = object()
        self.enterContext(patch.object(vm_storage, 'repository', return_value=self.repo))
        self.snapshot = {'vms_confirmadas': 0, 'com_credenciais': 0,
                         'credenciais_decifradas_nesta_conta': 0,
                         'teste_credenciais_solicitado': False,
                         'declaracoes_do_ip_atual': 0, 'marcador_sql_presente': True,
                         'cadastro_json_lido': False}
        self.inspect = self.enterContext(patch('scripts.database.migrate_vm_runtime.inspect',
                                               return_value=self.snapshot))
        self.enterContext(patch.object(reader, '_snapshot', None))
        self.enterContext(patch.object(reader, '_loaded_at', None))

    def refresh(self):
        with patch.object(reader, 'fetch_snapshot', side_effect=AssertionError('Legacy SQL forbidden')), \
                patch.object(Path, 'read_bytes', side_effect=AssertionError('Legacy JSON forbidden')):
            return reader.refresh()

    def test_empty_primary_is_ready_without_legacy_reader_or_key(self):
        self.assertTrue(self.refresh())
        self.inspect.assert_called_once_with(self.repo)
        status = json.loads(self.status.read_text())
        self.assertEqual(status['modo'], 'persistencia_sql_preparada')
        self.assertEqual(status['vms_confirmadas'], 0)
        self.assertIsNone(reader._snapshot)
        self.assertFalse(status['fallback_local_permitido'])
        self.assertFalse(reader.enabled())

    def test_only_aggregate_fields_are_published(self):
        self.snapshot.update(vms_confirmadas=2, secret='PRIVATE_SENTINEL')
        self.assertTrue(self.refresh())
        self.assertNotIn('PRIVATE_SENTINEL', self.status.read_text())
        self.assertEqual(json.loads(self.status.read_text())['vms_confirmadas'], 2)

    def test_sql_failure_replaces_ready_status_without_fallback(self):
        self.assertTrue(self.refresh())
        self.inspect.side_effect = RuntimeError('PRIVATE_DRIVER_ERROR')
        self.assertFalse(self.refresh())
        status = json.loads(self.status.read_text())
        self.assertEqual(status['modo'], 'indisponivel')
        self.assertIsNone(status['vms_confirmadas'])
        self.assertNotIn('PRIVATE_DRIVER_ERROR', self.status.read_text())
        result = audit.summarize_vm_primary_status(status, now=datetime.now(timezone.utc), max_age=10)
        self.assertFalse(result['prontidao_confirmada'])

    def test_consolidated_audit_only_reads_telemetry_without_sql(self):
        self.assertTrue(self.refresh())
        self.inspect.reset_mock()
        result = audit.inspect_reader('cadastro_vms', 'vm_catalog_reader')
        self.assertTrue(result['prontidao_confirmada'])
        self.assertEqual(result['backend'], 'postgresql_exclusivo')
        self.assertEqual(result['vms_confirmadas'], 0)
        self.inspect.assert_not_called()

    def test_old_reader_status_cannot_confirm_primary_mode(self):
        self.assertTrue(self.refresh())
        status = json.loads(self.status.read_text())
        status['modo'] = 'leitura_preparada'
        result = audit.summarize_vm_primary_status(status, now=datetime.now(timezone.utc), max_age=10)
        self.assertFalse(result['prontidao_confirmada'])

    def test_missing_marker_invalid_count_fallback_or_old_status_are_rejected(self):
        self.assertTrue(self.refresh())
        status = json.loads(self.status.read_text())
        now = datetime.now(timezone.utc)
        for key, value in (('vms_confirmadas', True), ('vms_confirmadas', -1),
                           ('marcador_sql_presente', False), ('fallback_local_permitido', True),
                           ('backend', 'legacy')):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                audit.summarize_vm_primary_status({**status, key: value}, now=now, max_age=10)
        result = audit.summarize_vm_primary_status(status, now=now + timedelta(seconds=11), max_age=10)
        self.assertFalse(result['prontidao_confirmada'])

    def test_primary_cli_default_reads_status_not_database_or_json(self):
        self.assertTrue(self.refresh())
        self.inspect.reset_mock()
        with patch('sys.stdout', new_callable=io.StringIO) as stream:
            self.assertEqual(cli.main([]), 0)
        report = json.loads(stream.getvalue())
        self.assertFalse(report['postgresql_acessado'])
        self.assertFalse(report['cadastro_json_lido'])
        self.inspect.assert_not_called()

    def test_primary_cli_explicit_database_check_without_telemetry_or_json(self):
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('Legacy JSON forbidden')), \
                patch('sys.stdout', new_callable=io.StringIO) as stream:
            self.assertEqual(cli.main(['--check-database']), 0)
        report = json.loads(stream.getvalue())
        self.assertTrue(report['estado_sql_confirmado'])
        self.assertFalse(report['telemetria_disponivel'])
        self.assertEqual(report['vms_confirmadas'], 0)
        self.inspect.assert_called_once_with(self.repo)

    def test_primary_cli_sql_failure_does_not_return_success_or_private_error(self):
        self.inspect.side_effect = RuntimeError('PRIVATE_DRIVER_ERROR')
        with patch('sys.stdout', new_callable=io.StringIO) as stream:
            self.assertEqual(cli.main(['--check-database']), 1)
        self.assertNotIn('PRIVATE_DRIVER_ERROR', stream.getvalue())


if __name__ == '__main__':
    unittest.main()
