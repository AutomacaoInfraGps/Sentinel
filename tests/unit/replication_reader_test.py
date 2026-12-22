"""SQL baseline validation never queries AD or replaces a different UI cache."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_replication_reader as audit
from services import replication_reader as reader
from services import operational_postgres
from services.operational_replication import prepare_replication_snapshot
from tests.unit import operational_replication_postgres_audit_test as baseline
from tests.unit import operational_replication_catalog_test as native


class ReplicationReaderTest(unittest.TestCase):
    def setUp(self):
        baseline.ReplicationPostgresAuditTest.setUp(self)
        for context in (
            patch.object(reader, 'CONFIG_PATH', self.root / 'read.json'),
            patch.object(reader, 'SYNC_CONFIG_PATH', self.root / 'sync.json'),
            patch.object(reader, 'STATUS_PATH', self.root / 'status.json'),
            patch.object(reader, 'SOURCE_PATH', self.source),
            patch.object(reader, '_snapshot', None), patch.object(reader, '_loaded_at', None),
            patch.object(reader, '_surfaces', {}), patch.object(reader, 'monotonic', return_value=100),
            patch.object(reader, '_now', return_value=self.snapshot.captured_at + timedelta(minutes=1)),
            patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}),
        ):
            context.start()
            self.addCleanup(context.stop)

    def prepare(self, **changes):
        return reader.prepare_snapshot(changes.get('source', self.source_row), changes.get('rows', self.rows),
                                       changes.get('errors', self.errors), changes.get('marker', self.marker),
                                       changes.get('zone', self.snapshot.catalog.source_timezone),
                                       changes.get('now', reader._now()))

    def load(self):
        reader.CONFIG_PATH.write_text('{"enabled":true}', encoding='utf-8-sig')
        with patch.object(reader, 'fetch_snapshot', return_value=self.prepare()):
            self.assertTrue(reader.refresh())

    def project(self, payload=None, surface='replicacao'):
        return reader.project_payload(native.payload() if payload is None else payload, audit_surface=surface)

    def test_disabled_mode_does_no_sql_and_keeps_payload(self):
        with patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertFalse(reader.refresh())
            self.assertEqual(self.project(), native.payload())
        fetch.assert_not_called()
        self.assertFalse(reader.STATUS_PATH.exists())

    def test_strict_flags_and_hml_context_are_blocked_before_reading_config_or_sql(self):
        for value in ('true', '{"enabled":1}', '{"enabled":"true"}', '{"enabled":false}'):
            reader.CONFIG_PATH.write_text(value)
            self.assertFalse(reader.enabled())
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(Path, 'read_text') as read, patch.object(operational_postgres, 'connect_collector') as connect:
                with self.assertRaises(reader.ReplicationReadError):
                    reader.fetch_snapshot()
            read.assert_not_called()
            connect.assert_not_called()

    def test_reconstructed_catalog_matches_original_digest_including_timezone_and_order(self):
        self.assertEqual(self.prepare(), self.snapshot.catalog)
        source = list(self.source_row)
        source[4] = source[4].astimezone(timezone(timedelta(hours=-3)))
        rows = []
        for row in reversed(self.rows):
            value = list(row)
            value[11] = value[11].astimezone(timezone(timedelta(hours=-3)))
            rows.append(tuple(value))
        self.assertEqual(self.prepare(source=source, rows=rows), self.snapshot.catalog)

    def test_row_and_error_tampering_are_blocked_even_when_sql_metadata_counts_and_marker_match(self):
        for index, value in ((4, 'Error'), (5, 'OTHER'), (6, 5), (7, 1), (12, 'PRIVATE')):
            row = list(self.rows[0])
            row[index] = value
            with self.assertRaises(reader.ReplicationReadError):
                self.prepare(rows=[tuple(row), self.rows[1]])
        with self.assertRaises(reader.ReplicationReadError):
            self.prepare(errors=[(1, 'PRIVATE_CHANGED', True)])

    def test_marker_and_origin_path_must_match_without_relying_on_capture_timestamp_equality(self):
        for marker in (None, (self.marker[0], '0' * 64, self.marker[2]), (self.marker[0], self.marker[1], '0' * 64)):
            with self.assertRaises(reader.ReplicationReadError):
                self.prepare(marker=marker)
        with patch.object(reader, 'SOURCE_PATH', self.root / 'different.json'), self.assertRaises(reader.ReplicationReadError):
            self.prepare()
        later = self.snapshot.captured_at + timedelta(minutes=5)
        self.assertEqual(self.prepare(now=later), self.snapshot.catalog)

    def test_wrong_timezone_future_and_expired_synchronization_do_not_become_valid_via_memory_refresh(self):
        with self.assertRaises(reader.ReplicationReadError):
            self.prepare(zone='UTC')
        for now in (self.marker[0] - timedelta(seconds=1), self.marker[0] + timedelta(seconds=reader.SYNC_TTL_SECONDS + 1)):
            with self.assertRaises(reader.ReplicationReadError):
                self.prepare(now=now)

    def test_historical_rows_and_errors_never_enter_the_snapshot(self):
        old = list(self.rows[0])
        old[0], old[1], old[2], old[-1] = 99, 'OLD.test', 'old.test', False
        self.assertEqual(self.prepare(rows=[*self.rows, tuple(old)], errors=[*self.errors, (99, 'PRIVATE', False)]),
                         self.snapshot.catalog)

    def test_exact_payload_uses_sql_without_altering_declared_values_or_adding_measurement_dates(self):
        self.load()
        payload = native.payload()
        before = deepcopy(payload)
        with patch.object(reader, 'fetch_snapshot') as fetch:
            result = self.project(payload)
        fetch.assert_not_called()
        self.assertEqual(result, before)
        self.assertEqual(payload, before)
        self.assertEqual(len(result['servidores']), 2)
        self.assertNotIn('coletado_em', result['servidores'][0])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['replicacao']['fontes']['postgresql'], 1)

    def test_newer_or_older_ui_cache_falls_back_without_invalidating_the_coherent_sql_baseline(self):
        self.load()
        for timestamp in ('2026-11-18T10:42:47', '2026-11-18T10:44:47'):
            payload = native.payload(timestamp=timestamp)
            self.assertEqual(self.project(payload), payload)
        self.assertIsNotNone(reader._snapshot)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['replicacao']['fallbacks_por_motivo'],
                         {'conteudo_ou_publicacao_divergente': 2})

    def test_null_absent_and_zero_counters_keep_their_distinct_representations(self):
        payload = native.payload(servidores=[native.row(falhas=None, parceiros=0, ultima_replicacao=None)])
        del payload['servidores'][0]['erros']
        catalog = native.build(payload)
        snapshot = prepare_replication_snapshot(catalog, self.source, self.snapshot.captured_at)
        source = (catalog.source_sha256, catalog.digest, catalog.source_timezone, catalog.publication_text,
                  catalog.publication, dict(catalog.totals))
        prepared = self.prepare(source=source, rows=[(*row, True) for row in catalog.rows],
                                errors=[(*row, True) for row in catalog.errors],
                                marker=(snapshot.captured_at, snapshot.digest, snapshot.config_hash))
        self.load()
        with patch.object(reader, 'fetch_snapshot', return_value=prepared):
            self.assertTrue(reader.refresh())
        result = self.project(payload)
        self.assertEqual(result, payload)
        self.assertIsNone(result['servidores'][0]['falhas'])
        self.assertEqual(result['servidores'][0]['parceiros'], 0)
        self.assertNotIn('erros', result['servidores'][0])
        self.assertIsNone(result['servidores'][0]['ultima_replicacao'])

    def test_alternative_schema_is_not_matched_by_name_or_inferred_sections(self):
        self.load()
        payload = {'timestamp': '2026-11-18T10:43:47', 'detalhes': {'controladores': [{'nome': 'DC_PRIVATE.example.test'}]}}
        self.assertEqual(self.project(payload), payload)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['replicacao']['fallbacks_por_motivo'],
                         {'formato_nao_suportado': 1})

    def test_same_publication_different_error_totals_or_section_falls_back(self):
        self.load()
        for payload in (native.payload(erros_operacionais=[]), native.payload(total_servidores=1),
                        native.payload(servidores=[native.row()])):
            self.assertEqual(self.project(payload), payload)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['replicacao']['fontes']['postgresql'], 0)

    def test_memory_ttl_disable_and_monotonic_regression_keep_source_payload(self):
        self.load()
        for value in (99, 111):
            with patch.object(reader, 'monotonic', return_value=value):
                self.assertIsNone(reader._catalog())
        reader.CONFIG_PATH.write_text('{"enabled":false}')
        self.assertEqual(self.project(), native.payload())

    def test_fetch_reads_sql_only_without_accessing_live_replication_json(self):
        reader.SYNC_CONFIG_PATH.write_text('{"source_timezone":"America/Sao_Paulo"}')
        with patch.object(reader, 'read_rows', return_value=(self.source_row, self.rows, self.errors, self.marker)), \
                patch.object(operational_postgres, 'connect_collector') as connect, \
                patch.object(Path, 'read_bytes') as read:
            self.assertEqual(reader.fetch_snapshot(), self.snapshot.catalog)
        read.assert_not_called()
        connect.assert_called_once_with(read_only=True)
        self.assertIsNone(reader._snapshot)

    def test_refresh_failure_clears_memory_and_never_exports_driver_errors_or_names(self):
        self.load()
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('PRIVATE_SECRET')):
            self.assertFalse(reader.refresh())
        self.assertIsNone(reader._snapshot)
        self.assertNotIn('PRIVATE', reader.STATUS_PATH.read_text())

    def test_default_audit_never_uses_sql_and_explicit_check_does_not_activate_or_export_messages(self):
        with patch.object(reader, 'fetch_snapshot') as fetch, patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        with patch.object(reader, 'fetch_snapshot', return_value=self.prepare()), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main(['--check-database']), 0)
        value = json.loads(output.getvalue())
        self.assertEqual(value['registros_confirmados'], 2)
        self.assertEqual(value['controladores_distintos'], 1)
        self.assertFalse(value['integracao_telas_ativada'])
        self.assertNotIn('PRIVATE', output.getvalue())
        self.assertIsNone(reader._snapshot)

    def test_status_is_aggregate_only_and_rejects_unknown_or_stale_data(self):
        self.load()
        self.project()
        with patch.object(reader, '_now', return_value=datetime.now(timezone.utc)):
            reader._publish_status('leitura_preparada', 'PRIVATE')
        text = reader.STATUS_PATH.read_text()
        self.assertNotIn('PRIVATE', text)
        self.assertTrue(audit._observed_status()['leitor_preparado'])
        value = json.loads(text)
        value['leituras_observadas']['por_superficie']['PRIVATE'] = {}
        reader.STATUS_PATH.write_text(json.dumps(value))
        with self.assertRaises(ValueError):
            audit._observed_status()

    def test_worker_is_optional_singleton_and_does_not_start_collectors(self):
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
