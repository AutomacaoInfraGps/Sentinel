from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from services import replication_reader as reader
from scripts.database import audit_replication_reader as audit, audit_readers as consolidated
from tests.unit import replication_report_storage_test as fixtures


class ReplicationReportPrimaryAuditTest(unittest.TestCase):
    configure = fixtures.ReplicationReportStorageTest.configure
    initialize = fixtures.ReplicationReportStorageTest.initialize

    def setUp(self):
        fixtures.ReplicationReportStorageTest.setUp(self)
        self.initialize()
        self.db.stored_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        for context in (patch.object(reader, 'STATUS_PATH', self.root / 'status.json'),
                        patch.object(reader, '_snapshot', ('legacy',)),
                        patch.object(reader, '_loaded_at', 100), patch.object(reader, '_surfaces', {})):
            self.enterContext(context)

    def test_worker_primary_is_readonly_no_json_and_counts_sources_not_unique_controllers(self):
        self.db.calls.clear()
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('No source JSON')):
            self.assertTrue(reader.refresh())
        status = json.loads(reader.STATUS_PATH.read_text())
        self.assertEqual(status['modo'], 'persistencia_sql_preparada')
        self.assertEqual(status['registros_por_fonte'], {'local': 2, 'publica': 1})
        self.assertEqual(status['registros_confirmados'], 3)
        self.assertEqual(self.db.calls, [True])
        self.assertIsNone(reader._snapshot)
        self.assertNotIn('PRIVATE', json.dumps(status))
        self.assertEqual(status['leituras_observadas']['por_superficie'], {})

    def test_audit_default_no_sql_and_explicit_check_reads_authority(self):
        reader.refresh()
        self.db.calls.clear()
        self.assertTrue(audit.inspect_primary()['prontidao_confirmada'])
        self.assertEqual(self.db.calls, [])
        result = audit.inspect_primary(check_database=True)
        self.assertTrue(result['estado_sql_confirmado'])
        self.assertFalse(result['cadastro_json_lido'])
        self.assertEqual(result['registros_por_fonte'], {'local': 2, 'publica': 1})
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_cli_and_seventeen_domain_consolidated_recognize_primary(self):
        reader.refresh()
        with redirect_stdout(StringIO()) as output:
            self.assertEqual(audit.main([]), 0)
        self.assertEqual(json.loads(output.getvalue())['backend'], 'postgresql_exclusivo')
        self.db.calls.clear()
        result = consolidated.inspect_reader('replicacao_declarada', 'replication_reader')
        self.assertTrue(result['prontidao_confirmada'])
        self.assertTrue(result['contagens_nao_sao_controladores_unicos'])
        self.assertEqual(self.db.calls, [])
        self.assertEqual(len(consolidated.READERS), 17)

    def test_missing_or_partial_configuration_cannot_report_healthy_zero(self):
        self.db.row = None
        self.assertFalse(reader.refresh())
        self.assertFalse(audit.inspect_primary(check_database=True)['estado_sql_confirmado'])
        self.config.unlink()
        self.db.calls.clear()
        self.assertFalse(reader.refresh())
        self.assertFalse(audit.inspect_primary()['configuracao_confirmada'])
        self.assertEqual(self.db.calls, [])

    def test_explicit_empty_and_missing_source_remain_distinct(self):
        self.repo.save({'local': {'servidores': []}, 'publica': None}, expected_revision=1)
        self.assertTrue(reader.refresh())
        result = consolidated.inspect_reader('replicacao_declarada', 'replication_reader')
        self.assertTrue(result['prontidao_confirmada'])
        self.assertEqual(result['registros_por_fonte'], {'local': 0, 'publica': None})

    def test_stale_wrong_totals_invalid_sources_and_future_persistence_are_rejected(self):
        reader.refresh()
        original = json.loads(reader.STATUS_PATH.read_text())
        now = datetime.now(timezone.utc)
        for field, value in (('registros_confirmados', 99), ('registros_confirmados', True),
                             ('registros_por_fonte', {'local': None, 'publica': None}),
                             ('registros_por_fonte', {'local': 2, 'publica': True}),
                             ('modo', 'leitura_preparada'), ('fallback_local_permitido', True),
                             ('consultado_em_utc', (now - timedelta(seconds=20)).isoformat()),
                             ('relatorio_persistido_em', (now + timedelta(seconds=20)).isoformat())):
            status = dict(original, **{field: value})
            try:
                result = consolidated.summarize_replication_primary_status(status, now=now, max_age=10)
            except ValueError:
                continue
            self.assertFalse(result['prontidao_confirmada'])


if __name__ == '__main__':
    unittest.main()
