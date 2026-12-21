"""Optional certificate metadata reads fail closed without touching collection or keys."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from services import certificate_reader as reader
from scripts.database import audit_certificate_reader as audit
from tests.unit.operational_certificate_postgres_audit_test import raw


class CertificateReaderTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('services.certificate_report_storage.enabled', return_value=False))
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        for name, filename in (('CONFIG_PATH', 'config.json'), ('STATUS_PATH', 'status.json'), ('SOURCE_PATH', 'source.json')):
            p = patch.object(reader, name, root / filename)
            p.start()
            self.addCleanup(p.stop)
        p = patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'})
        p.start()
        self.addCleanup(p.stop)
        reader._snapshot, reader._loaded_at, reader._surfaces = None, None, {}
        catalog = reader.build_certificate_catalog(raw())
        self.source = ('sentinel_certificados_relatorio_legado', catalog.source_sha256, catalog.digest,
                       False, None, None, None, None)
        self.rows = list(catalog.rows)
        reader.SOURCE_PATH.write_bytes(raw())

    def activate(self):
        reader.CONFIG_PATH.write_text('{"enabled":true}')
        with patch.object(reader, 'fetch_snapshot', return_value=tuple(self.rows)):
            self.assertTrue(reader.refresh())

    def test_missing_or_false_flag_never_connects(self):
        with patch.object(reader, 'fetch_snapshot') as fetch:
            for config in (None, '{}', '{"enabled":false}', '{"enabled":"true"}', '[]', 'bad'):
                if config is not None:
                    reader.CONFIG_PATH.write_text(config)
                self.assertFalse(reader.refresh())
            fetch.assert_not_called()

    def test_runtime_guard_before_file_or_sql_access(self):
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(Path, 'read_bytes') as read:
                self.assertFalse(reader.enabled())
                self.assertIsNone(reader.start_reader())
                with self.assertRaises(reader.CertificateReadError):
                    reader.fetch_snapshot()
                read.assert_not_called()

    def test_prepare_requires_full_metadata_and_source_match(self):
        self.assertEqual(reader.prepare_snapshot(raw(), self.source, self.rows), tuple(self.rows))
        for data in (raw(subject='OTHER_PRIVATE'), raw() + b' '):
            with self.assertRaises(reader.CertificateReadError):
                reader.prepare_snapshot(data, self.source, self.rows)
        source = list(self.source)
        source[2] = '0' * 64
        with self.assertRaises(reader.CertificateReadError):
            reader.prepare_snapshot(raw(), source, self.rows)

    def test_sql_read_only_and_stable_source_no_memory_activation(self):
        with patch('services.operational_postgres.connect_collector') as connect, \
                patch.object(reader, 'read_rows', return_value=(self.source, self.rows)):
            self.assertEqual(reader.fetch_snapshot(), tuple(self.rows))
            connect.assert_called_once_with(read_only=True)
            self.assertIsNone(reader._snapshot)
        with patch('services.operational_postgres.connect_collector'), \
                patch.object(reader, 'read_rows', return_value=(self.source, self.rows)), \
                patch.object(Path, 'read_bytes', side_effect=[raw(), raw(subject='CHANGED_PRIVATE')]):
            with self.assertRaises(reader.CertificateReadError):
                reader.fetch_snapshot()

    def test_payload_preserves_shape_aliases_order_and_no_request_sql(self):
        self.activate()
        record = json.loads(raw())
        upper = {'Thumbprint': record['thumbprint'], 'Subject': record['subject'],
                 'Issuer': record['issuer'], 'NotAfter': record['notAfter'], 'subject': None}
        with patch.object(reader, 'fetch_snapshot') as fetch:
            for payload in (record, [record], upper):
                self.assertEqual(reader.project_payload(payload, audit_surface='validade_certificados'), payload)
            fetch.assert_not_called()
        self.assertEqual(reader._surfaces['validade_certificados']['fontes'], {'postgresql': 3, 'cache_local': 0})

    def test_changed_unknown_conflicting_duplicate_empty_or_private_fields_keep_local(self):
        self.activate()
        record = json.loads(raw())
        for payload in ([record, record], [], dict(record, subject='CHANGED_PRIVATE'),
                        dict(record, Subject='CONFLICT_PRIVATE'), dict(record, password='SECRET_PRIVATE'),
                        json.loads(raw(thumbprint='B' * 40)), 'bad'):
            self.assertEqual(reader.project_payload(payload, audit_surface='validade_certificados'), payload)
        self.assertEqual(reader._surfaces['validade_certificados']['fontes']['postgresql'], 0)
        self.assertNotIn('PRIVATE', json.dumps(reader.read_audit_snapshot()))

    def test_expired_future_or_disabled_memory_falls_back(self):
        self.activate()
        for age in (11, -1):
            with patch.object(reader, 'monotonic', return_value=reader._loaded_at + age):
                reader.project_payload(json.loads(raw()), audit_surface='validade_certificados')
        self.assertEqual(reader._surfaces['validade_certificados']['fallbacks_por_motivo'], {'snapshot_indisponivel': 2})
        reader.CONFIG_PATH.write_text('{"enabled":false}')
        reader.project_payload(json.loads(raw()), audit_surface='validade_certificados')
        self.assertEqual(reader._surfaces['validade_certificados']['fontes']['cache_local'], 2)

    def test_failure_clears_memory_and_only_safe_diagnostic_is_published(self):
        self.activate()
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('SECRET_PRIVATE')):
            self.assertFalse(reader.refresh())
        self.assertIsNone(reader._snapshot)
        self.assertIsNone(reader._loaded_at)
        status = reader.STATUS_PATH.read_text()
        self.assertNotIn('PRIVATE', status)
        self.assertEqual(json.loads(status)['diagnostico'], 'falha_na_leitura')

    def test_disable_during_fetch_does_not_activate(self):
        self.activate()
        with patch.object(reader, 'enabled', side_effect=[True, False]), \
                patch.object(reader, 'fetch_snapshot', return_value=tuple(self.rows)):
            self.assertFalse(reader.refresh())
        self.assertIsNone(reader._snapshot)

    def test_unknown_surface_blocked(self):
        with self.assertRaises(ValueError):
            reader.project_payload({}, audit_surface='refresh')

    def test_worker_singleton_and_optional_failure(self):
        with patch.object(reader, '_worker', None), patch.object(reader.threading, 'Thread') as thread:
            worker = reader.start_reader()
            self.assertIs(reader.start_reader(), worker)
            thread.assert_called_once()
            worker.start.assert_called_once()

    def test_default_audit_no_sql_explicit_check_does_not_activate(self):
        with patch.object(reader, 'fetch_snapshot', return_value=tuple(self.rows)) as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
            fetch.assert_not_called()
            self.assertFalse(json.loads(output.getvalue())['postgresql_acessado'])
            output.seek(0)
            output.truncate(0)
            self.assertEqual(audit.main(['--check-database']), 0)
            result = json.loads(output.getvalue())
            self.assertTrue(result['metadados_sql_conferem'])
            self.assertEqual(result['certificados_confirmados'], 1)
            self.assertIsNone(reader._snapshot)
            self.assertNotIn('PRIVATE', output.getvalue())

    def test_status_is_aggregate_only_and_stale_or_unknown_counts_rejected(self):
        self.activate()
        reader.project_payload(json.loads(raw()), audit_surface='validade_certificados')
        reader._publish_status('leitura_preparada', None)
        status = json.loads(reader.STATUS_PATH.read_text())
        status['PRIVATE'] = 'SECRET_PRIVATE'
        reader.STATUS_PATH.write_text(json.dumps(status))
        self.assertNotIn('PRIVATE', json.dumps(audit._observed_status()))
        for change in ('stale', 'surface', 'count'):
            invalid = deepcopy(status)
            if change == 'stale':
                invalid['consultado_em_utc'] = (datetime.now(timezone.utc) - timedelta(seconds=11)).isoformat()
            elif change == 'surface':
                invalid['leituras_observadas']['por_superficie']['PRIVATE'] = {}
            else:
                invalid['leituras_observadas']['por_superficie']['validade_certificados']['fontes']['postgresql'] = -1
            reader.STATUS_PATH.write_text(json.dumps(invalid))
            with self.assertRaises(ValueError):
                audit._observed_status()


if __name__ == '__main__':
    unittest.main()
