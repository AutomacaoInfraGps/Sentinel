"""Metadata SQL projection cannot add regionals, infer UF or change device state."""

from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_regional_metadata_reader as audit
from scripts.database.sync_regional_metadata_catalog import _marker
from services import operational_postgres
from services import regional_metadata_reader as reader
from tests.unit.operational_regional_metadata_sync_test import catalog, rows, parents


class RegionalMetadataReaderTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.catalog = catalog()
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
                                       changes.get('rows', rows(self.catalog)),
                                       changes.get('parents', parents(self.catalog)), changes.get('now', self.now))

    def load(self):
        reader.CONFIG_PATH.write_text('{"enabled":true}', encoding='utf-8-sig')
        with patch.object(reader, 'fetch_snapshot', return_value=self.prepare()):
            self.assertTrue(reader.refresh())

    def record(self):
        return dict(zip(reader.FIELDS, self.catalog.rows[0]))

    def project(self, value=None, **kwargs):
        return reader.project_record(self.record() if value is None else value, audit_surface='regionais', **kwargs)

    def test_disabled_mode_never_reads_sql_or_writes_status(self):
        with patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertFalse(reader.refresh())
            self.assertEqual(self.project(), self.record())
        fetch.assert_not_called()
        self.assertFalse(reader.STATUS_PATH.exists())

    def test_strict_flags_and_hml_context_block_before_sql(self):
        for value in ('true', '{"enabled":1}', '{"enabled":"true"}', '{"enabled":false}'):
            reader.CONFIG_PATH.write_text(value)
            self.assertFalse(reader.enabled())
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(operational_postgres, 'connect_collector') as connect:
                with self.assertRaises(reader.MetadataReadError):
                    reader.fetch_snapshot()
                connect.assert_not_called()

    def test_sql_reconstruction_validates_marker_digest_independently_of_a_new_capture(self):
        self.assertEqual(self.prepare(), self.catalog)
        marker = list(_marker(self.catalog))
        marker[0] = marker[0].astimezone(timezone(timedelta(hours=-3)))
        self.assertEqual(self.prepare(marker=tuple(marker)), self.catalog)

    def test_changed_content_same_counts_and_invalid_uf_never_pass_via_unchanged_marker(self):
        for index, value in ((1, 'OTHER_PRIVATE'), (2, 'OTHER_PRIVATE'), (3, 'RJ'), (4, 'RJ')):
            row = list(rows(self.catalog)[0])
            row[index] = value
            with self.assertRaises(reader.MetadataReadError):
                self.prepare(rows=[tuple(row)])

    def test_marker_hash_count_capture_and_future_or_expired_clocks_are_rejected(self):
        for index, value in ((2, '0' * 64), (3, '0' * 64), (4, '0' * 64), (5, True), (5, 2),
                             (0, self.now + timedelta(seconds=1)), (0, self.catalog.source[2].replace(tzinfo=None))):
            marker = list(_marker(self.catalog))
            marker[index] = value
            with self.assertRaises(reader.MetadataReadError):
                self.prepare(marker=tuple(marker))
        with self.assertRaises(reader.MetadataReadError):
            self.prepare(now=self.catalog.source[2] + timedelta(seconds=reader.SYNC_TTL_SECONDS + 1))
        with self.assertRaises(reader.MetadataReadError):
            self.prepare(marker=None)

    def test_parents_must_already_exist_be_present_and_have_the_same_name(self):
        for values in ([], [('REG_PRIVATE', 'OTHER_PRIVATE', True)], [('REG_PRIVATE', 'NAME_PRIVATE', False)],
                       [*parents(self.catalog), *parents(self.catalog)]):
            with self.assertRaises(reader.MetadataReadError):
                self.prepare(parents=values)

    def test_historical_metadata_not_adopted_and_presence_must_be_boolean(self):
        old = ('REG_OLD', 'OLD_PRIVATE', 'ADDRESS_PRIVATE', 'RJ', 'RJ', False)
        self.assertEqual(self.prepare(rows=[*rows(self.catalog), old]), self.catalog)
        for values in ([*rows(self.catalog), *rows(self.catalog)], [(*self.catalog.rows[0], 1)], []):
            with self.assertRaises(reader.MetadataReadError):
                self.prepare(rows=values)

    def test_projection_preserves_code_nested_devices_sla_scope_and_maintenance(self):
        self.load()
        record = {**self.record(), 'servidores': [{'status': 'offline', 'senha': 'LOCAL_PRIVATE'}],
                  'contatos_sla': ['LOCAL_PRIVATE'], 'em_manutencao': True, 'status': 'maintenance'}
        result = self.project(record)
        self.assertEqual(result, record)
        self.assertIsNot(result, record)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['regionais']['fontes']['postgresql'], 1)

    def test_unknown_codes_conflicting_identity_and_changed_local_metadata_stay_local(self):
        self.load()
        for record in ({**self.record(), 'codigo': 'REG_OTHER'}, {**self.record(), 'codigo_regional': 'REG_OTHER'},
                       {**self.record(), 'nome': 'NEW_NAME_PRIVATE'}, {**self.record(), 'uf': 'RJ'},
                       {**self.record(), 'descricao': None}):
            self.assertEqual(self.project(record), record)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['regionais']['fontes']['postgresql'], 0)

    def test_missing_metadata_is_not_filled_and_no_code_is_guessed_from_name(self):
        self.load()
        record = {'codigo': 'REG_PRIVATE', 'nome': 'NAME_PRIVATE'}
        self.assertEqual(self.project(record), record)
        self.assertNotIn('uf', self.project(record))
        self.assertEqual(self.project({'nome': 'NAME_PRIVATE'}), {'nome': 'NAME_PRIVATE'})
        self.assertEqual(self.project({'nome': 'NAME_PRIVATE'}, regional='REG_PRIVATE'), {'nome': 'NAME_PRIVATE'})

    def test_memory_ttl_negative_age_and_disable_preserve_local_copy(self):
        self.load()
        for clock in (99, 111):
            with patch.object(reader, 'monotonic', return_value=clock):
                self.assertEqual(self.project(), self.record())
        reader.CONFIG_PATH.write_text('{"enabled":false}')
        self.assertEqual(self.project(), self.record())

    def test_fetch_bulk_repeatable_read_only_never_reads_parent_json_or_activates(self):
        connection, cursor = MagicMock(), MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchone.side_effect = [('sentinel', 'sentinel_collector', 5433), self.catalog.source, _marker(self.catalog)]
        cursor.fetchall.side_effect = [rows(self.catalog), parents(self.catalog)]
        with patch.object(operational_postgres, 'connect_collector') as connect, patch.object(Path, 'read_bytes') as read:
            connect.return_value.__enter__.return_value = connection
            self.assertEqual(reader.fetch_snapshot(), self.catalog)
            connect.assert_called_once_with(read_only=True)
            read.assert_not_called()
        self.assertIsNone(reader._snapshot)
        self.assertTrue(all(call.args[0].startswith(('SELECT ', 'SET ')) for call in cursor.execute.call_args_list))
        self.assertEqual(cursor.execute.call_args_list[0].args[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        connection.commit.assert_not_called()

    def test_failure_clears_memory_and_never_exports_descriptions_or_driver_messages(self):
        self.load()
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('SECRET_PRIVATE')):
            self.assertFalse(reader.refresh())
        self.assertIsNone(reader._snapshot)
        self.assertNotIn('PRIVATE', reader.STATUS_PATH.read_text())

    def test_audit_default_no_sql_explicit_check_no_activation_and_safe_whitelist(self):
        with patch.object(reader, 'fetch_snapshot', return_value=self.catalog) as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
            fetch.assert_not_called()
            self.assertEqual(audit.main(['--check-database']), 0)
            fetch.assert_called_once_with()
            self.assertNotIn('PRIVATE', output.getvalue())
        self.assertIsNone(reader._snapshot)
        self.load()
        self.project()
        reader._publish_status('leitura_preparada', None)
        with patch.object(audit, 'datetime') as clock:
            clock.now.return_value = self.now
            clock.fromisoformat.side_effect = datetime.fromisoformat
            self.assertTrue(audit._observed_status()['leitor_preparado'])
            status = json.loads(reader.STATUS_PATH.read_text())
            status['leituras_observadas']['por_superficie']['ADDRESS_PRIVATE'] = {}
            reader.STATUS_PATH.write_text(json.dumps(status))
            with self.assertRaises(ValueError):
                audit._observed_status()

    def test_worker_guard_singleton_and_unknown_surface(self):
        with self.assertRaises(ValueError):
            reader.project_record(self.record(), audit_surface='PRIVATE')
        with patch.object(reader, '_worker', None), patch.object(reader.threading, 'Thread') as thread:
            with patch.object(reader, 'allowed_runtime', return_value=False):
                self.assertIsNone(reader.start_reader())
                thread.assert_not_called()
            reader.start_reader()
            thread.return_value.start.assert_called_once_with()
            self.assertIs(reader.start_reader(), thread.return_value)


if __name__ == '__main__':
    unittest.main()
