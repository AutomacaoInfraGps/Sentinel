from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import MagicMock, patch
import unittest

from scripts.database import audit_switch_reader as audit
from services import switch_reader as reader
from services import operational_postgres
from services.operational_switch_postgres import prepare_switch_snapshot
from tests.unit.operational_switch_catalog_test import cache, regionals


class SwitchReaderTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.config = Path(temporary.name) / 'read.json'
        self.now = datetime(2026, 12, 7, 19, tzinfo=timezone.utc)
        self.record = deepcopy(cache()['Switch A'])
        self.record['warning_problemas'] = []
        self.publication = prepare_switch_snapshot({'Switch A': self.record}, regionals(), self.now, True)
        self.rows = [(*row, True) for row in self.publication.rows]
        self.marker = (self.publication.published_at, self.publication.digest)
        self.snapshot = reader.prepare_snapshot(self.publication, self.rows, self.marker, self.now)
        for context in (
            patch.object(reader, 'CONFIG_PATH', self.config),
            patch.object(reader, 'STATUS_PATH', self.config.parent / 'status.json'),
            patch.object(reader, '_snapshot', {}), patch.object(reader, '_loaded_at', None),
            patch.object(reader, '_worker', None),
            patch.object(reader, '_read_counts', {'postgresql': 0, 'cache_local': 0}),
            patch.object(reader, '_last_projection', None), patch.object(reader, '_protected_count', 0),
            patch.object(reader, '_surface_reads', {}),
            patch.object(reader, '_now', return_value=self.now),
            patch.object(reader, 'monotonic', return_value=100.0),
            patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}),
        ):
            context.start()
            self.addCleanup(context.stop)

    def enable(self):
        self.config.write_text('{"enabled":true}', encoding='utf-8')

    def load(self):
        self.enable()
        with patch.object(reader, 'fetch_snapshot', return_value=self.snapshot):
            self.assertTrue(reader.refresh())

    def test_default_lookup_and_projection_have_no_config_sql_or_thread_io(self):
        with patch.object(reader, 'enabled') as enabled, patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertIsNone(reader.lookup(self.record))
            result = reader.project(self.record)
            self.assertEqual(result, self.record)
            result['modelo'] = 'changed'
            self.assertNotEqual(result['modelo'], self.record['modelo'])
        enabled.assert_not_called()
        fetch.assert_not_called()
        self.assertFalse(reader.STATUS_PATH.exists())

    def test_enabled_is_explicit_boolean_and_refuses_hml_other_machine_and_typos(self):
        for machine, mode, value in (
            ('OTHER', 'production', '{"enabled":true}'), ('RIGEL', 'hml', '{"enabled":true}'),
            ('RIGEL', 'prodution', '{"enabled":true}'), ('RIGEL', 'production', '{}'),
            ('RIGEL', 'production', '{"enabled":"true"}'), ('RIGEL', 'production', 'invalid'),
        ):
            self.config.write_text(value)
            with patch.dict(os.environ, {'COMPUTERNAME': machine, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(reader, 'fetch_snapshot') as fetch:
                self.assertFalse(reader.enabled())
                self.assertFalse(reader.refresh())
            fetch.assert_not_called()
        self.enable()
        self.assertTrue(reader.enabled())

    def test_fetch_refuses_hml_before_publication_and_credentials(self):
        with patch.dict(os.environ, {'SENTINEL_RUNTIME_MODE': 'hml'}), \
                patch.object(reader, 'load_switch_publication') as publication, \
                patch.object(operational_postgres, 'connect_collector') as connect:
            with self.assertRaises(ValueError):
                reader.fetch_snapshot()
        publication.assert_not_called()
        connect.assert_not_called()

    def test_fetch_uses_consistent_read_only_transaction_and_exact_source(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = self.marker
        cursor.fetchall.return_value = self.rows
        with patch.object(reader, 'load_switch_publication', return_value=self.publication), \
                patch.object(operational_postgres, 'connect_collector') as connect, \
                patch.object(operational_postgres, '_identity') as identity:
            connect.return_value.__enter__.return_value = connection
            self.assertEqual(reader.fetch_snapshot(), self.snapshot)
        connect.assert_called_once_with(read_only=True)
        identity.assert_called_once_with(cursor)
        calls = cursor.execute.call_args_list
        self.assertIn('REPEATABLE READ, READ ONLY', calls[0].args[0])
        self.assertIn('host(ip)', calls[-1].args[0])
        self.assertEqual(calls[-1].args[1], (reader.SOURCE,))
        self.assertTrue(all(call.args[0].startswith(('SET ', 'SELECT ')) for call in calls))

    def test_full_publication_and_row_equality_are_required_not_just_marker(self):
        altered = list(self.rows[0])
        altered[15] = 'offline'
        cases = ((replace(self.publication, full_inventory=False), self.rows, self.marker),
                 (self.publication, [], self.marker), (self.publication, [tuple(altered)], self.marker),
                 (self.publication, self.rows, None),
                 (self.publication, self.rows, (self.now, 'wrong-digest')),
                 (self.publication, self.rows * 2, self.marker))
        for publication, rows, marker in cases:
            with self.subTest(marker=marker), self.assertRaises(ValueError):
                reader.prepare_snapshot(publication, rows, marker, self.now)

    def test_future_publication_and_future_observations_are_rejected(self):
        with self.assertRaises(ValueError):
            reader.prepare_snapshot(self.publication, self.rows, self.marker, self.now - timedelta(seconds=1))
        row = list(self.publication.rows[0])
        row[16] = self.now + timedelta(minutes=1)
        publication = replace(self.publication, rows=(tuple(row),))
        with self.assertRaises(ValueError):
            reader.prepare_snapshot(publication, [(*row, True)], self.marker, self.now)

    def test_unbound_duplicate_ip_and_local_identities_are_not_merged(self):
        records = {'A': dict(self.record), 'B': dict(self.record, hostid='200', regional='UNBOUND'),
                   'Local': dict(self.record, local_only=True, hostid=None)}
        publication = prepare_switch_snapshot(records, regionals(), self.now, True)
        rows = [(*row, True) for row in publication.rows]
        snapshot = reader.prepare_snapshot(publication, rows, (self.now, publication.digest), self.now)
        self.assertEqual(len(snapshot), 3)
        self.assertIsNone(snapshot[('zabbix', '200')]['codigo_regional'])
        self.assertIn(('local', 'local'), snapshot)

    def test_failed_refresh_clears_memory_and_does_not_leak_exception(self):
        self.load()
        logger = MagicMock()
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('PRIVATE_password')):
            self.assertFalse(reader.refresh(logger))
        self.assertIsNone(reader._loaded_at)
        self.assertEqual(reader._snapshot, {})
        self.assertNotIn('PRIVATE', str(logger.warning.call_args_list))

    def test_disable_during_fetch_discards_result(self):
        with patch.object(reader, 'enabled', side_effect=[True, False]), \
                patch.object(reader, 'fetch_snapshot', return_value=self.snapshot):
            self.assertFalse(reader.refresh())
        self.assertEqual(reader._snapshot, {})

    def test_disabled_or_expired_memory_uses_local_without_sql(self):
        self.load()
        self.config.write_text('{"enabled":false}')
        self.assertIsNone(reader.lookup(self.record))
        self.enable()
        with patch.object(reader, 'monotonic', return_value=111.0), patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertEqual(reader.project(self.record), self.record)
        fetch.assert_not_called()

    def test_batch_checks_flag_once_and_never_opens_sql(self):
        self.load()
        with patch.object(reader, 'enabled', return_value=True) as enabled, patch.object(reader, 'fetch_snapshot') as fetch:
            records = [deepcopy(self.record) for _ in range(173)]
            self.assertEqual(reader.project_records(records), records)
        enabled.assert_called_once_with()
        fetch.assert_not_called()

    def test_empty_batch_does_no_io_and_bad_key_count_is_rejected(self):
        with patch.object(reader, '_batch_snapshot') as snapshot:
            self.assertEqual(reader.project_records([]), [])
            with self.assertRaises(ValueError):
                reader.project_records([self.record], cache_keys=[])
        snapshot.assert_not_called()

    def test_lookup_is_exact_returns_copy_and_does_not_guess_by_name_or_ip(self):
        self.load()
        for hostid in (None, '', '0100', '200', True, '100.0'):
            self.assertIsNone(reader.lookup(dict(self.record, hostid=hostid)))
        self.assertIsNotNone(reader.lookup(dict(self.record, hostid=100)))
        result = reader.lookup(self.record)
        result['status'] = 'changed'
        self.assertNotEqual(reader.lookup(self.record)['status'], 'changed')
        self.assertIsNone(reader.lookup(dict(self.record, local_only=True)))

    def test_local_only_requires_explicit_cache_key_not_display_name(self):
        record = dict(self.record, local_only=True)
        publication = prepare_switch_snapshot({'LOCAL-NAME': record}, regionals(), self.now, True)
        self.snapshot = reader.prepare_snapshot(publication, [(*row, True) for row in publication.rows],
                                                (self.now, publication.digest), self.now)
        self.load()
        self.assertIsNone(reader.lookup(record))
        self.assertIsNotNone(reader.lookup(record, cache_key='LOCAL-NAME'))
        self.assertIsNone(reader.lookup(record, cache_key='Other'))

    def test_legacy_same_observation_keeps_format_and_all_local_metadata(self):
        self.load()
        record = dict(self.record, modelo='manual-model', is_core=False,
                      firmware_version='local-firmware', credential_ref='PRIVATE')
        self.assertEqual(reader.project(record), record)

    def test_newer_local_missing_time_address_and_binding_mismatch_stay_local(self):
        self.load()
        for changes in ({'ultima_verificacao': self.now.isoformat()}, {'ultima_verificacao': None},
                        {'ultima_verificacao': '14:00'}, {'ip': '192.0.2.99'}, {'regional': 'OTHER'}):
            record = dict(self.record, **changes)
            self.assertEqual(reader.project(record), record)

    def test_protected_states_and_local_diagnostics_are_preserved(self):
        self.load()
        for changes in ({'status': 'maintenance'}, {'em_manutencao': True}, {'status': 'inativo'},
                        {'ativo': False}, {'warning_problemas': ['PRIVATE']}, {'warning_problemas': 'invalid'},
                        {'em_manutencao': 'false'}, {'ativo': 1}, {'local_only': 'true'}):
            record = dict(self.record, **changes)
            self.assertEqual(reader.project(record), record)

    def test_aware_local_timestamp_preserves_its_offset(self):
        self.load()
        record = dict(self.record, ultima_verificacao='2026-11-16T10:00:00-03:00')
        result = reader.project(record)
        self.assertEqual(result['ultima_verificacao'], '2026-11-16T11:00:00-03:00')

    def test_equal_time_numeric_maintenance_fields_are_not_retyped(self):
        record = dict(self.record, maintenance_status=0, maintenance_type=1, maintenanceid=123)
        publication = prepare_switch_snapshot({'Switch A': record}, regionals(), self.now, True)
        self.snapshot = reader.prepare_snapshot(publication, [(*row, True) for row in publication.rows],
                                                (self.now, publication.digest), self.now)
        self.load()
        self.assertEqual(reader.project(record), record)
        self.assertIs(type(reader.project(record)['maintenanceid']), int)

    def test_newer_sql_projects_status_and_time_without_touching_manual_metadata(self):
        self.load()
        record = dict(self.record, status='online', ultima_verificacao='2026-11-16T10:00:00',
                      modelo='manual', firmware_version='local', is_core=False)
        result = reader.project(record)
        self.assertEqual(result['status'], self.record['status'])
        self.assertEqual(result['ultima_verificacao'], self.record['ultima_verificacao'])
        for key in ('modelo', 'firmware_version', 'is_core'):
            self.assertEqual(result[key], record[key])
        self.assertEqual(record['status'], 'online')

    def test_same_time_conflict_and_missing_alert_texts_keep_local(self):
        self.load()
        for changes in ({'status': 'offline'}, {'maintenance_status': '1'}):
            record = dict(self.record, **changes)
            self.assertEqual(reader.project(record), record)
        for key, value in (('status_reason', 'PRIVATE'), ('status_details', {'reason': 'PRIVATE'}),
                           ('warning_resumo', 'PRIVATE'), ('warning_problemas', ['PRIVATE'])):
            record = dict(self.record, status='online', ultima_verificacao='2026-11-16T10:00:00', **{key: value})
            self.assertEqual(reader.project(record), record)

    def test_default_audit_has_no_database_or_writes(self):
        with patch.object(reader, 'fetch_snapshot') as fetch, redirect_stdout(io.StringIO()) as output:
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertFalse(result['leitura_postgresql_habilitada'])
        self.assertFalse(result['integracao_telas_ativada'])
        self.assertTrue(result['worker_instalado'])
        self.assertFalse(result['postgresql_acessado'])
        self.assertFalse(self.config.exists())

    def test_explicit_audit_is_read_only_and_does_not_enable_reader(self):
        with patch.object(reader, 'fetch_snapshot', return_value=self.snapshot), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(audit.main(['--check-database']), 0)
        result = json.loads(output.getvalue())
        self.assertTrue(result['postgresql_acessado'])
        self.assertTrue(result['publicacao_sql_confere'])
        self.assertFalse(result['leitura_postgresql_habilitada'])
        self.assertFalse(result['integracao_telas_ativada'])
        self.assertFalse(self.config.exists())
        self.assertNotIn('PRIVATE', output.getvalue())

    def test_explicit_audit_refuses_hml_and_sanitizes_failures(self):
        with patch.dict(os.environ, {'SENTINEL_RUNTIME_MODE': 'hml'}), \
                patch.object(reader, 'fetch_snapshot') as fetch, redirect_stdout(io.StringIO()):
            self.assertEqual(audit.main(['--check-database']), 1)
        fetch.assert_not_called()
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('PRIVATE_password')), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(audit.main(['--check-database']), 1)
        self.assertNotIn('PRIVATE', output.getvalue())


if __name__ == '__main__':
    unittest.main()
