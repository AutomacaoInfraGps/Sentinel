"""Health telemetry does not fabricate user actions or retain identities."""

import io
import json
from unittest.mock import patch
import unittest

from services import notification_state_primary as primary
from services import notification_state_reader as reader
from scripts.database import audit_notification_state_reader as cli
from tests.unit import notification_state_primary_test as fixtures


class NotificationStatePrimaryAuditTest(unittest.TestCase):
    setUp = fixtures.NotificationStatePrimaryTest.setUp
    activate = fixtures.NotificationStatePrimaryTest.activate

    def prepare(self):
        self.activate()
        for item in (patch.object(reader, 'STATUS_PATH', self.root / 'status.json'),
                     patch.object(reader, '_snapshot', {'OLD_PRIVATE': {}}),
                     patch.object(reader, '_loaded_at', 0)):
            item.start()
            self.addCleanup(item.stop)

    def test_existing_worker_checks_primary_without_legacy_fetch_or_user_writes(self):
        self.prepare()
        with patch.object(reader, 'fetch_snapshot') as legacy:
            self.assertTrue(reader.refresh())
        legacy.assert_not_called()
        self.assertIsNone(reader._snapshot)
        self.assertIsNone(reader._loaded_at)
        status = json.loads(reader.STATUS_PATH.read_text())
        self.assertEqual(status['modo'], 'persistencia_sql_preparada')
        self.assertNotIn('PRIVATE', json.dumps(status))
        self.assertFalse(any(query.startswith(('INSERT', 'UPDATE')) for query in self.database.queries))

    def test_worker_reports_failure_without_restoring_snapshot_or_local_state(self):
        self.prepare()
        with patch.object(primary, 'check_database', side_effect=OSError('PRIVATE')):
            self.assertFalse(reader.refresh())
        status = json.loads(reader.STATUS_PATH.read_text())
        self.assertEqual(status['modo'], 'indisponivel')
        self.assertIsNone(reader._snapshot)
        self.assertNotIn('PRIVATE', json.dumps(status))

    def test_observed_write_only_after_real_backend_operation_not_healthcheck(self):
        self.prepare()
        reader.refresh()
        with patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(cli.main([]), 0)
        report = json.loads(output.getvalue())
        self.assertTrue(report['prontidao_confirmada'])
        self.assertFalse(report['escrita_backend_observada'])
        primary.record('PRIVATE_USER', 'seen', ['PRIVATE_ID'])
        reader.refresh()
        with patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(cli.main([]), 0)
        report = json.loads(output.getvalue())
        self.assertTrue(report['escrita_backend_observada'])
        self.assertNotIn('PRIVATE', output.getvalue())

    def test_default_audit_never_connects_but_explicit_check_validates_sql(self):
        self.prepare()
        reader.refresh()
        with patch('services.operational_postgres.connect_collector') as connect, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(cli.main([]), 0)
            connect.assert_not_called()
        self.assertFalse(json.loads(output.getvalue())['postgresql_acessado'])
        with patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(cli.main(['--check-database']), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report['usuarios'], 2)
        self.assertTrue(report['conteudo_sql_validado'])
        self.assertFalse(report['escrita_backend_observada'])

    def test_explicit_audit_failure_does_not_leak_exception_or_enable_fallback(self):
        self.prepare()
        with patch.object(primary, 'check_database', side_effect=OSError('PRIVATE')), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(cli.main(['--check-database']), 1)
        report = json.loads(output.getvalue())
        self.assertFalse(report['conteudo_sql_validado'])
        self.assertFalse(report['fallback_local_preservado'])
        self.assertNotIn('PRIVATE', output.getvalue())

    def test_invalid_configuration_never_runs_legacy_audit_or_fetch(self):
        self.prepare()
        primary.CONFIG_PATH.write_text('{')
        with patch.object(reader, 'fetch_snapshot') as fetch, \
                patch.object(cli, '_observed_status') as legacy, \
                patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(cli.main([]), 1)
        fetch.assert_not_called()
        legacy.assert_not_called()


if __name__ == '__main__':
    unittest.main()
