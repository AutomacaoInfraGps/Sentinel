from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from services import certificate_reader as reader
from scripts.database import audit_certificate_reader as audit
from scripts.database import audit_readers as consolidated
from tests.unit import certificate_report_storage_test as fixtures


class CertificateReportPrimaryAuditTest(unittest.TestCase):
    configure = fixtures.CertificateReportStorageTest.configure

    def setUp(self):
        fixtures.CertificateReportStorageTest.setUp(self)
        self.configure()
        self.db.stored_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        self.enterContext(patch.object(reader, 'SOURCE_PATH', self.source))
        self.enterContext(patch.object(reader, 'STATUS_PATH', self.root / 'status.json'))
        self.enterContext(patch.object(reader, '_snapshot', ('old snapshot',)))
        self.enterContext(patch.object(reader, '_loaded_at', 100))
        self.enterContext(patch.object(reader, '_surfaces', {}))

    def test_existing_worker_publishes_readonly_primary_status_without_source_file(self):
        self.db.calls.clear()
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('No source JSON')):
            self.assertTrue(reader.refresh())
        status = json.loads(reader.STATUS_PATH.read_text())
        self.assertEqual(status['modo'], 'persistencia_sql_preparada')
        self.assertEqual(status['registros_confirmados'], 2)
        self.assertEqual(status['revisao'], 1)
        self.assertEqual(self.db.calls, [True])
        self.assertIsNone(reader._snapshot)
        self.assertFalse(self.source.exists())
        self.assertNotIn('PRIVATE', json.dumps(status))
        self.assertEqual(status['leituras_observadas']['por_superficie'], {})

    def test_default_audit_uses_only_local_status_and_explicit_mode_checks_current_sql(self):
        reader.refresh()
        self.factory.reset_mock()
        result = audit.inspect_primary()
        self.assertTrue(result['prontidao_confirmada'])
        self.assertFalse(result['postgresql_acesso_tentado'])
        self.factory.assert_not_called()
        result = audit.inspect_primary(check_database=True)
        self.assertTrue(result['estado_sql_confirmado'])
        self.assertTrue(result['postgresql_acessado'])
        self.assertFalse(result['cadastro_json_lido'])
        self.assertEqual(result['registros_confirmados'], 2)
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_primary_cli_and_consolidated_adapter_never_require_legacy_reader_enabled(self):
        reader.refresh()
        self.assertFalse(reader.enabled())
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(audit.main([]), 0)
        self.assertEqual(json.loads(output.getvalue())['backend'], 'postgresql_exclusivo')
        self.factory.reset_mock()
        result = consolidated.inspect_reader('certificados_legados', 'certificate_reader')
        self.assertTrue(result['prontidao_confirmada'])
        self.assertFalse(result['fallback_local_permitido'])
        self.assertEqual(result['registros_confirmados'], 2)
        self.assertEqual(len(consolidated.READERS), 17)
        self.factory.assert_not_called()

    def test_missing_authority_or_sql_failure_is_not_successful_empty_report(self):
        self.db.row = None
        self.assertFalse(reader.refresh())
        status = json.loads(reader.STATUS_PATH.read_text())
        self.assertIsNone(status['registros_confirmados'])
        self.assertEqual(status['modo'], 'indisponivel')
        result = consolidated.inspect_reader('certificados_legados', 'certificate_reader')
        self.assertFalse(result['prontidao_confirmada'])
        result = audit.inspect_primary(check_database=True)
        self.assertFalse(result['estado_sql_confirmado'])
        self.assertIsNone(result['postgresql_acessado'])

    def test_initialized_empty_report_is_ready_with_zero_entries(self):
        self.repo.save([], expected_revision=1)
        self.assertTrue(reader.refresh())
        result = consolidated.inspect_reader('certificados_legados', 'certificate_reader')
        self.assertTrue(result['prontidao_confirmada'])
        self.assertEqual(result['registros_confirmados'], 0)

    def test_invalid_config_never_uses_old_telemetry_or_source(self):
        reader.refresh()
        self.config.unlink()
        self.factory.reset_mock()
        self.assertFalse(reader.refresh())
        result = consolidated.inspect_reader('certificados_legados', 'certificate_reader')
        self.assertFalse(result['prontidao_confirmada'])
        result = audit.inspect_primary(check_database=True)
        self.assertFalse(result['configuracao_confirmada'])
        self.assertFalse(result['postgresql_acesso_tentado'])
        self.factory.assert_not_called()

    def test_stale_legacy_status_invalid_counts_and_future_persistence_are_not_ready(self):
        reader.refresh()
        original = json.loads(reader.STATUS_PATH.read_text())
        now = datetime.now(timezone.utc)
        for field, value in (('modo', 'leitura_preparada'), ('registros_confirmados', True),
                             ('revisao', 0), ('fallback_local_permitido', True),
                             ('consultado_em_utc', (now - timedelta(seconds=20)).isoformat()),
                             ('relatorio_persistido_em', (now + timedelta(seconds=20)).isoformat())):
            status = dict(original, **{field: value})
            try:
                result = consolidated.summarize_certificate_primary_status(status, now=now, max_age=10)
            except ValueError:
                continue
            self.assertFalse(result['prontidao_confirmada'])
