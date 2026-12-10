"""Native firmware reads never infer associations or import scheduler execution."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_switch_firmware_reader as audit
from scripts.database.sync_switch_firmware_catalog import _marker
from services import operational_postgres
from services import switch_firmware_reader as reader
from tests.unit.operational_switch_firmware_sync_test import catalog, stored
from tests.unit.operational_switch_firmware_sources_audit_test import firmware


class SwitchFirmwareReaderTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.catalog = catalog(when='2026-11-19T12:00:00+00:00')
        self.now = self.catalog.source[2] + timedelta(minutes=1)
        for context in (
            patch.object(reader, 'CONFIG_PATH', self.root / 'read.json'),
            patch.object(reader, 'STATUS_PATH', self.root / 'status.json'),
            patch.object(reader, '_snapshot', None), patch.object(reader, '_loaded_at', None),
            patch.object(reader, '_surfaces', {}), patch.object(reader, 'monotonic', return_value=100),
            patch.object(reader, '_now', return_value=self.now),
            patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}),
        ):
            context.start()
            self.addCleanup(context.stop)

    def prepare(self, **changes):
        return reader.prepare_snapshot(changes.get('initial', self.catalog.source),
                                       changes.get('marker', _marker(self.catalog)),
                                       changes.get('rows', stored(self.catalog)), changes.get('now', self.now))

    def load(self):
        reader.CONFIG_PATH.write_text('{"enabled":true}', encoding='utf-8-sig')
        with patch.object(reader, 'fetch_snapshot', return_value=self.prepare()):
            self.assertTrue(reader.refresh())

    def project(self, records=None):
        return reader.project_records([firmware()] if records is None else records, audit_surface='switches')

    def test_disabled_reader_never_reads_sql_or_writes_status(self):
        with patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertFalse(reader.refresh())
            self.assertEqual(self.project(), [firmware()])
        fetch.assert_not_called()
        self.assertFalse(reader.STATUS_PATH.exists())

    def test_strict_flags_and_context_block_before_sql(self):
        for value in ('true', '{"enabled":1}', '{"enabled":"true"}', '{"enabled":false}'):
            reader.CONFIG_PATH.write_text(value)
            self.assertFalse(reader.enabled())
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(operational_postgres, 'connect_collector') as connect:
                with self.assertRaises(reader.FirmwareReadError):
                    reader.fetch_snapshot()
                connect.assert_not_called()

    def test_reconstruction_checks_hashes_order_typed_clock_and_all_fields(self):
        self.assertEqual(self.prepare(), self.catalog)
        marker = list(_marker(self.catalog))
        marker[0] = marker[0].astimezone(timezone(timedelta(hours=-3)))
        self.assertEqual(self.prepare(marker=tuple(marker)), self.catalog)
        for index, value in ((0, 2), (2, 'OTHER_PRIVATE'), (3, 'OTHER_PRIVATE'), (5, 'OTHER_PRIVATE'),
                             (6, 'OTHER_PRIVATE'), (7, '2026-11-18T16:01:00Z'),
                             (8, self.catalog.rows[0][8] + timedelta(seconds=1)),
                             (10, 'sem_correspondencia'), (11, True), (-1, 1)):
            row = list(stored(self.catalog)[0])
            row[index] = value
            with self.assertRaises(reader.FirmwareReadError):
                self.prepare(rows=[tuple(row)])

    def test_marker_hash_counts_capture_future_and_expiration_fail_closed(self):
        for index, value in ((1, '0' * 64), (2, '0' * 64), (3, '0' * 64), (4, True), (4, 2),
                             (0, self.now + timedelta(seconds=1)),
                             (0, self.catalog.source[2].replace(tzinfo=None))):
            marker = list(_marker(self.catalog))
            marker[index] = value
            with self.assertRaises(reader.FirmwareReadError):
                self.prepare(marker=tuple(marker))
        with self.assertRaises(reader.FirmwareReadError):
            self.prepare(now=self.catalog.source[2] + timedelta(seconds=reader.SYNC_TTL_SECONDS + 1))
        with self.assertRaises(reader.FirmwareReadError):
            self.prepare(marker=None)

    def test_history_is_not_adopted_and_duplicate_hosts_are_rejected(self):
        old = list(stored(self.catalog)[0])
        old[1], old[-1] = 'OLD_PRIVATE', False
        self.assertEqual(self.prepare(rows=[*stored(self.catalog), tuple(old)]), self.catalog)
        with self.assertRaises(reader.FirmwareReadError):
            self.prepare(rows=stored(self.catalog) * 2)

    def test_exact_projection_preserves_order_extra_local_display_fields_and_input(self):
        self.load()
        source = [firmware(checked_at_brasilia='LOCAL_FORMAT', id=123)]
        original = deepcopy(source)
        with patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertEqual(self.project(source), source)
        self.assertEqual(source, original)
        fetch.assert_not_called()
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['switches']['fontes']['postgresql'], 1)

    def test_different_host_never_matches_by_ip_name_or_regional(self):
        self.load()
        source = [firmware(host='OTHER_PRIVATE')]
        self.assertEqual(self.project(source), source)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['switches']['fallbacks_por_motivo'],
                         {'identidade_nao_confirmada': 1})

    def test_local_newer_or_changed_record_remains_local_without_enrichment(self):
        self.load()
        for field, value in (('checked_at_utc', '2026-12-01T00:00:00Z'), ('current_version', 'NEW_PRIVATE'),
                             ('model', 'OTHER_PRIVATE'), ('regional', 'OTHER_PRIVATE'), ('ip_address', '192.0.2.2')):
            source = [firmware(**{field: value})]
            self.assertEqual(self.project(source), source)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['switches']['fontes']['postgresql'], 0)

    def test_duplicates_and_partial_records_stay_local(self):
        self.load()
        for source in ([firmware(), firmware()], [{'host': firmware()['host']}], [None]):
            self.assertEqual(self.project(source), source)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['switches']['fontes']['postgresql'], 0)

    def test_memory_expiration_negative_age_and_disable_keep_local_inventory(self):
        self.load()
        for clock in (99, 111):
            with patch.object(reader, 'monotonic', return_value=clock):
                self.assertEqual(self.project(), [firmware()])
        reader.CONFIG_PATH.write_text('{"enabled":false}')
        self.assertEqual(self.project(), [firmware()])

    def test_fetch_bulk_read_only_without_sqlite_or_live_capture_or_memory_activation(self):
        connection, cursor = MagicMock(), MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchone.side_effect = [('sentinel', 'sentinel_collector', 5433), self.catalog.source, _marker(self.catalog)]
        cursor.fetchall.return_value = stored(self.catalog)
        with patch.object(operational_postgres, 'connect_collector') as connect, patch.object(Path, 'read_bytes') as read:
            connect.return_value.__enter__.return_value = connection
            self.assertEqual(reader.fetch_snapshot(), self.catalog)
            connect.assert_called_once_with(read_only=True)
            read.assert_not_called()
        self.assertIsNone(reader._snapshot)
        queries = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertTrue(all(sql.startswith(('SELECT ', 'SET ')) for sql in queries))
        self.assertFalse(any('scheduled_updates' in sql for sql in queries))
        connection.commit.assert_not_called()

    def test_failure_clears_memory_and_never_publishes_driver_errors_or_identities(self):
        self.load()
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('SECRET_PRIVATE')):
            self.assertFalse(reader.refresh())
        self.assertIsNone(reader._snapshot)
        self.assertNotIn('PRIVATE', reader.STATUS_PATH.read_text())

    def test_default_audit_no_sql_explicit_check_no_activation_and_aggregate_only(self):
        with patch.object(reader, 'fetch_snapshot', return_value=self.catalog) as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
            fetch.assert_not_called()
            self.assertEqual(audit.main(['--check-database']), 0)
            fetch.assert_called_once_with()
            self.assertNotIn('PRIVATE', output.getvalue())
        self.assertIsNone(reader._snapshot)

    def test_status_whitelist_rejects_host_keys_and_worker_is_guarded_singleton(self):
        self.load()
        self.project()
        reader._publish_status('leitura_preparada', None)
        with patch.object(audit, 'datetime') as clock:
            clock.now.return_value = self.now
            clock.fromisoformat.side_effect = datetime.fromisoformat
            self.assertTrue(audit._observed_status()['leitor_preparado'])
            status = json.loads(reader.STATUS_PATH.read_text())
            status['leituras_observadas']['por_superficie']['HOST_PRIVATE'] = {}
            reader.STATUS_PATH.write_text(json.dumps(status))
            with self.assertRaises(ValueError):
                audit._observed_status()
        with patch.object(reader, '_worker', None), patch.object(reader.threading, 'Thread') as thread:
            with patch.object(reader, 'allowed_runtime', return_value=False):
                self.assertIsNone(reader.start_reader())
                thread.assert_not_called()
            reader.start_reader()
            self.assertIs(reader.start_reader(), thread.return_value)
            thread.return_value.start.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
