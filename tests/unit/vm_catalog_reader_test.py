"""VM registration reads cannot overwrite observations, infer bindings or load access data into SQL memory."""

from copy import deepcopy
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_vm_catalog_reader as audit
from services import vm_catalog_reader as reader
from services import operational_postgres
from tests.unit import operational_vm_postgres_audit_test as baseline
from tests.unit import operational_vm_catalog_test as native

NOW = datetime(2026, 12, 10, 18, tzinfo=timezone.utc)


class VMCatalogReaderTest(unittest.TestCase):
    def setUp(self):
        baseline.VMPostgresAuditTest.setUp(self)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.raw_source = json.dumps([native.vm()]).encode()
        self.raw_regions = json.dumps(native.REGIONS).encode()
        self.metadata = [row[:7] for row in self.rows]
        (self.root / 'vms.json').write_bytes(self.raw_source)
        (self.root / 'regions.json').write_bytes(self.raw_regions)
        for context in (
            patch.object(reader, 'CONFIG_PATH', self.root / 'read.json'),
            patch.object(reader, 'SOURCE_PATH', self.root / 'vms.json'),
            patch.object(reader, 'REGIONAL_PATH', self.root / 'regions.json'),
            patch.object(reader, 'STATUS_PATH', self.root / 'status.json'),
            patch.object(reader, '_snapshot', None), patch.object(reader, '_loaded_at', None),
            patch.object(reader, '_surfaces', {}), patch.object(reader, 'monotonic', return_value=100),
            patch.object(reader, '_now', return_value=NOW),
            patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}),
        ):
            context.start()
            self.addCleanup(context.stop)

    def prepare(self, **changes):
        return reader.prepare_snapshot(changes.get('raw_source', self.raw_source), changes.get('raw_regions', self.raw_regions),
                                       changes.get('source', self.source), changes.get('rows', self.metadata),
                                       changes.get('parents', self.parents))

    def load(self):
        reader.CONFIG_PATH.write_text('{"enabled":true}', encoding='utf-8-sig')
        with patch.object(reader, 'fetch_snapshot', return_value=self.prepare()):
            self.assertTrue(reader.refresh())

    def record(self):
        return {key: value for key, value in native.vm().items() if key in reader.FIELDS}

    def project(self, records=None):
        return reader.project_records([self.record()] if records is None else records, audit_surface='vms')

    def test_disabled_reader_keeps_local_and_does_no_sql_or_status_write(self):
        with patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertFalse(reader.refresh())
            self.assertEqual(self.project(), [self.record()])
        fetch.assert_not_called()
        self.assertFalse(reader.STATUS_PATH.exists())

    def test_strict_flags_and_runtime_guard_before_files_or_sql(self):
        for value in ('true', '{"enabled":1}', '{"enabled":"true"}', '{"enabled":false}'):
            reader.CONFIG_PATH.write_text(value)
            self.assertFalse(reader.enabled())
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(Path, 'read_bytes') as read, patch.object(operational_postgres, 'connect_collector') as connect:
                with self.assertRaises(reader.VMReadError):
                    reader.fetch_snapshot()
                read.assert_not_called()
                connect.assert_not_called()

    def test_prepared_memory_contains_only_registration_fields_no_credentials_or_observations(self):
        source = json.dumps([native.vm(status='running', last_check='without-timezone', processors=999,
                                      details={'secret': 'DETAIL_PRIVATE'})]).encode()
        result = self.prepare(raw_source=source)
        self.assertEqual(set(result['VM_PRIVATE']), set(reader.FIELDS))
        for value in ('SECRET_PRIVATE', 'ACCOUNT_PRIVATE', 'DETAIL_PRIVATE', 'running', 'unknown', 'without-timezone'):
            self.assertNotIn(value, json.dumps(result))

    def test_unrelated_regional_hash_digest_and_live_monitoring_changes_do_not_block_registration(self):
        source = list(self.source)
        source[1], source[3] = '0' * 64, '0' * 64
        self.assertEqual(self.prepare(source=source), self.prepare())
        regions = deepcopy(native.REGIONS)
        regions['regionais']['REG_OTHER']['servidores'] = [{'status': 'offline'}]
        self.assertEqual(self.prepare(raw_regions=json.dumps(regions).encode()), self.prepare())

    def test_metadata_drift_same_ip_other_id_and_duplicate_records_are_never_adopted(self):
        for index, value in ((0, 'OTHER_PRIVATE'), (1, 'OTHER_PRIVATE'), (2, '192.0.2.2'), (6, 'OTHER_PRIVATE')):
            row = list(self.metadata[0])
            row[index] = value
            with self.assertRaises(ValueError):
                self.prepare(rows=[tuple(row)])
        with self.assertRaises(ValueError):
            self.prepare(rows=self.metadata * 2)
        with self.assertRaises(ValueError):
            self.prepare(rows=[])

    def test_unreviewed_regionals_and_missing_or_inactive_parent_remain_blocked(self):
        for raw in ([native.vm(regional='REG_OTHER')], [native.vm(regional='RG_RIO_DE_JANEIRO')]):
            with self.assertRaises(ValueError):
                self.prepare(raw_source=json.dumps(raw).encode())
        for parents in ([], [(self.parents[0][0], False)]):
            with self.assertRaises(ValueError):
                self.prepare(parents=parents)

    def test_exact_projection_no_new_optional_fields_input_unchanged_and_no_sql_during_request(self):
        self.load()
        records = [self.record()]
        before = deepcopy(records)
        with patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertEqual(self.project(records), records)
        self.assertEqual(before, records)
        self.assertNotIn('description', self.project()[0])
        self.assertEqual(self.project([dict(self.record(), description='')])[0]['description'], '')
        fetch.assert_not_called()
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['vms']['fontes']['postgresql'], 3)

    def test_local_new_metadata_and_unknown_identity_preserved_without_ip_matching(self):
        self.load()
        for field, value in (('id', 'NEW_PRIVATE'), ('name', 'NEW_PRIVATE'), ('ip', '192.0.2.2'), ('regional', 'REG_OTHER')):
            records = [dict(self.record(), **{field: value})]
            self.assertEqual(self.project(records), records)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['vms']['fontes']['postgresql'], 0)

    def test_duplicate_response_ids_never_get_projected_or_merged(self):
        self.load()
        records = [self.record(), self.record()]
        self.assertEqual(self.project(records), records)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['vms']['fontes']['postgresql'], 0)

    def test_memory_ttl_negative_age_and_disable_keep_local(self):
        self.load()
        for clock in (99, 111):
            with patch.object(reader, 'monotonic', return_value=clock):
                self.assertEqual(self.project(), [self.record()])
        reader.CONFIG_PATH.write_text('{"enabled":false}')
        self.assertEqual(self.project(), [self.record()])

    def test_fetch_uses_bulk_repeatable_read_only_queries_without_observation_columns_or_commit(self):
        connection, cursor = MagicMock(), MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchone.side_effect = [('sentinel', 'sentinel_collector', 5433), self.source]
        cursor.fetchall.side_effect = [self.metadata, self.parents]
        with patch.object(operational_postgres, 'connect_collector') as connect:
            connect.return_value.__enter__.return_value = connection
            self.assertEqual(reader.fetch_snapshot(), self.prepare())
            connect.assert_called_once_with(read_only=True)
        self.assertIsNone(reader._snapshot)
        queries = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertTrue(all(sql.startswith(('SET ', 'SELECT ')) for sql in queries))
        self.assertFalse(any('status_declarado' in sql or 'ultima_verificacao' in sql for sql in queries))
        connection.commit.assert_not_called()

    def test_changed_file_during_fetch_and_refresh_failure_never_preserve_old_sql_memory(self):
        self.load()
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('SECRET_PRIVATE_DRIVER')):
            self.assertFalse(reader.refresh())
        self.assertIsNone(reader._snapshot)
        self.assertNotIn('PRIVATE', reader.STATUS_PATH.read_text())
        with patch.object(Path, 'read_bytes', side_effect=[self.raw_source, self.raw_regions, b'changed', self.raw_regions]), \
                patch.object(operational_postgres, 'connect_collector') as connect:
            cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.side_effect = [('sentinel', 'sentinel_collector', 5433), self.source]
            cursor.fetchall.side_effect = [self.metadata, self.parents]
            with self.assertRaises(reader.VMReadError):
                reader.fetch_snapshot()

    def test_default_audit_no_sql_explicit_check_no_activation_and_no_private_data(self):
        with patch.object(reader, 'fetch_snapshot', return_value=self.prepare()) as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
            fetch.assert_not_called()
            self.assertEqual(audit.main(['--check-database']), 0)
            fetch.assert_called_once_with()
            self.assertNotIn('PRIVATE', output.getvalue())
        self.assertIsNone(reader._snapshot)

    def test_aggregate_status_whitelist_rejects_identity_keys(self):
        self.load()
        self.project()
        reader._publish_status('leitura_preparada', None)
        with patch.object(audit, 'datetime') as clock:
            clock.now.return_value = NOW
            clock.fromisoformat.side_effect = datetime.fromisoformat
            self.assertTrue(audit._observed_status()['leitor_preparado'])
            status = json.loads(reader.STATUS_PATH.read_text())
            status['leituras_observadas']['por_superficie']['VM_PRIVATE'] = {}
            reader.STATUS_PATH.write_text(json.dumps(status))
            with self.assertRaises(ValueError):
                audit._observed_status()

    def test_worker_guard_singleton_and_surface_validation(self):
        with self.assertRaises(ValueError):
            reader.project_records([], audit_surface='PRIVATE')
        with patch.object(reader, '_worker', None), patch.object(reader.threading, 'Thread') as thread:
            with patch.object(reader, 'allowed_runtime', return_value=False):
                self.assertIsNone(reader.start_reader())
                thread.assert_not_called()
            reader.start_reader()
            self.assertIs(reader.start_reader(), thread.return_value)
            thread.return_value.start.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
