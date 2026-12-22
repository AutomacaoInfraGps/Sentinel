"""Inventory projection never overwrites observations, credentials or native bindings."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_server_catalog_reader as audit
from services import server_catalog_reader as reader
from services import operational_postgres
from tests.unit import operational_server_postgres_audit_test as fixtures


class ServerCatalogReaderTest(unittest.TestCase):
    def setUp(self):
        fixtures.OperationalServerPostgresAuditTest.setUp(self)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        for context in (
            patch.object(reader, 'CONFIG_PATH', root / 'flag.json'),
            patch.object(reader, 'SOURCE_PATH', root / 'source.json'),
            patch.object(reader, 'STATUS_PATH', root / 'status.json'),
            patch.object(reader, '_snapshot', None), patch.object(reader, '_loaded_at', None),
            patch.object(reader, '_surfaces', {}), patch.object(reader, 'monotonic', return_value=100),
            patch.object(reader, '_now', return_value=self.snapshot.published_at + timedelta(minutes=1)),
            patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}),
        ):
            context.start()
            self.addCleanup(context.stop)

    def prepare(self, **changes):
        return reader.prepare_snapshot(self.snapshot, self.regions, changes.get('rows', self.rows),
                                       changes.get('marker', self.marker), changes.get('now', reader._now()))

    def load(self):
        reader.CONFIG_PATH.write_text('{"enabled":true}', encoding='utf-8-sig')
        with patch.object(reader, 'fetch_snapshot', return_value=self.prepare()):
            self.assertTrue(reader.refresh())

    def record(self):
        return deepcopy(self.source['regionais']['REG_A']['servidores'][0])

    def project(self, record=None, **kwargs):
        return reader.project_record(self.record() if record is None else record, regional=kwargs.get('regional', 'REG_A'),
                                     audit_surface=kwargs.get('surface', 'servidores'))

    def test_default_disabled_does_not_query_sql_or_write_files(self):
        with patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertFalse(reader.refresh())
            record = self.record()
            self.assertEqual(self.project(record), record)
        fetch.assert_not_called()
        self.assertEqual(list(reader.CONFIG_PATH.parent.iterdir()), [])

    def test_flags_are_strict_booleans_and_hml_is_blocked_before_source_or_sql(self):
        for value in ('true', '{"enabled":1}', '{"enabled":"true"}', '{"enabled":false}'):
            reader.CONFIG_PATH.write_text(value)
            self.assertFalse(reader.enabled())
        self.load()
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(Path, 'read_bytes') as read, patch.object(operational_postgres, 'connect_collector') as connect:
                with self.assertRaises(reader.CatalogReadError):
                    reader.fetch_snapshot()
            read.assert_not_called()
            connect.assert_not_called()

    def test_sql_can_have_newer_observations_but_only_metadata_enters_memory(self):
        row = list(self.rows[0])
        row[8], row[10], row[11] = 'offline', row[10] + timedelta(minutes=1), 100
        result = self.prepare(rows=[tuple(row)])
        self.assertEqual(set(result[('REG_A', 'srv1')]), set(reader.FIELDS))
        for forbidden in ('status', 'tempo_resposta', 'ultima_verificacao', 'senha', 'usuario'):
            self.assertNotIn(forbidden, result[('REG_A', 'srv1')])

    def test_missing_legacy_or_conflicting_marker_blocks_snapshot(self):
        for marker in (None, (self.marker[0], self.snapshot.legacy_digest), (self.marker[0], '0' * 64)):
            with self.assertRaises(reader.CatalogReadError):
                self.prepare(marker=marker)

    def test_changed_inventory_and_duplicate_rows_are_not_hidden_by_matching_marker(self):
        row = list(self.rows[0])
        row[5] = 'DIFFERENT'
        for rows in ([tuple(row)], [*self.rows, *self.rows], []):
            with self.assertRaises((reader.CatalogReadError, ValueError)):
                self.prepare(rows=rows)

    def test_historical_records_are_not_adopted(self):
        old = list(self.rows[0])
        old[1], old[-1] = 'OLD', False
        result = self.prepare(rows=[*self.rows, tuple(old)])
        self.assertEqual(set(result), {('REG_A', 'srv1')})

    def test_observation_error_event_and_maintenance_metadata_are_preserved(self):
        self.load()
        record = self.record()
        record.update(status='warning', tempo_resposta=999, ultima_verificacao='NEWER_LOCAL',
                      coletado_em='NEWER_LOCAL', erro='original', changed_at='event-clock',
                      credential_ref='PRIVATE_REF', details={'cpu': 93})
        before = deepcopy(record)
        self.assertEqual(self.project(record), before)
        self.assertEqual(record, before)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['servidores']['fontes']['postgresql'], 1)

    def test_protected_and_inactive_records_keep_local_state(self):
        self.load()
        for field, value in (('status', 'maintenance'), ('status', 'disabled'), ('ativo', False), ('em_manutencao', True)):
            record = self.record()
            record[field] = value
            self.assertEqual(self.project(record), record)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['servidores']['fontes']['cache_local'], 4)

    def test_no_name_ip_casefold_or_cross_regional_identity_fallback(self):
        self.load()
        for field, value in (('id', None), ('id', 'SRV1'), ('ip', '192.0.2.2'), ('regional', 'REG_B'),
                             ('codigo_regional', 'REG_B'), ('tipo_monitoramento', 'vm')):
            record = self.record()
            record[field] = value
            self.assertEqual(self.project(record), record)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['servidores']['fontes']['postgresql'], 0)

    def test_missing_payload_fields_are_not_added_or_inferred(self):
        self.load()
        record = {'id': 'srv1', 'ip': '192.0.2.1', 'status': 'unknown'}
        self.assertEqual(set(self.project(record)), set(record))
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['servidores']['fontes']['postgresql'], 1)

    def test_expired_disabled_and_regressed_monotonic_clock_use_local_fallback(self):
        self.load()
        for value in (99, 111):
            with patch.object(reader, 'monotonic', return_value=value):
                self.assertIsNone(reader._lookup(self.record(), 'REG_A'))
        reader.CONFIG_PATH.write_text('{"enabled":false}')
        self.assertIsNone(reader._lookup(self.record(), 'REG_A'))

    def test_failed_refresh_clears_memory_and_sanitizes_diagnostic(self):
        self.load()
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('PRIVATE_PASSWORD')):
            self.assertFalse(reader.refresh())
        self.assertIsNone(reader._snapshot)
        text = reader.STATUS_PATH.read_text()
        self.assertNotIn('PRIVATE', text)
        self.assertEqual(json.loads(text)['diagnostico'], 'falha_na_leitura')

    def test_future_source_is_rejected(self):
        with self.assertRaises(reader.CatalogReadError):
            self.prepare(now=self.snapshot.published_at - timedelta(seconds=1))

    def test_fetch_is_readonly_and_does_not_activate_reader(self):
        reader.SOURCE_PATH.write_text(json.dumps(self.source), encoding='utf-8')
        with patch.object(reader, 'read_rows', return_value=(self.regions, self.rows, self.marker)), \
                patch.object(operational_postgres, 'connect_collector') as connect:
            self.assertEqual(len(reader.fetch_snapshot()), 1)
        connect.assert_called_once_with(read_only=True)
        self.assertIsNone(reader._snapshot)
        self.assertFalse(reader.CONFIG_PATH.exists())

    def test_default_audit_has_no_sql_and_explicit_audit_does_not_activate_or_export_identifiers(self):
        with patch.object(reader, 'fetch_snapshot') as fetch, patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        with patch.object(reader, 'fetch_snapshot', return_value=self.prepare()), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main(['--check-database']), 0)
        self.assertEqual(json.loads(output.getvalue())['servidores_confirmados_e_validados'], 1)
        for secret in ('PRIVATE', 'srv1', '192.0.2.1'):
            self.assertNotIn(secret, output.getvalue())
        self.assertIsNone(reader._snapshot)

    def test_status_roundtrip_is_aggregate_only_and_stale_or_unknown_surfaces_are_rejected(self):
        self.load()
        self.project()
        with patch.object(reader, '_now', return_value=datetime.now(timezone.utc)):
            reader._publish_status('leitura_preparada', 'PRIVATE')
        self.assertTrue(audit._observed_status()['leitor_preparado'])
        raw = reader.STATUS_PATH.read_text()
        self.assertNotIn('PRIVATE', raw)
        value = json.loads(raw)
        value['leituras_observadas']['por_superficie']['PRIVATE'] = {}
        reader.STATUS_PATH.write_text(json.dumps(value))
        with self.assertRaises(ValueError):
            audit._observed_status()

    def test_worker_is_optional_and_singleton(self):
        worker = MagicMock()
        with patch.object(reader, '_worker', None), patch.object(reader.threading, 'Thread', return_value=worker):
            self.assertIs(reader.start_reader(), worker)
            self.assertIs(reader.start_reader(), worker)
            worker.start.assert_called_once()
        with patch.object(reader, 'allowed_runtime', return_value=False), patch.object(reader.threading, 'Thread') as factory:
            self.assertIsNone(reader.start_reader())
            factory.assert_not_called()


if __name__ == '__main__':
    unittest.main()
