"""Admin SQL reads keep approval, stale observations and current evidence separate."""

from copy import deepcopy
from datetime import timedelta
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_admin_reader as audit
from services import admin_reader as reader
from services import operational_postgres
from tests.unit import operational_admin_postgres_audit_test as baseline
from tests.unit.operational_admin_catalog_test import sources


class AdminReaderTest(unittest.TestCase):
    def setUp(self):
        baseline.AdminPostgresAuditTest.setUp(self)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for context in (
            patch.object(reader, 'CONFIG_PATH', self.root / 'read.json'),
            patch.object(reader, 'STATUS_PATH', self.root / 'status.json'),
            patch.object(reader, '_snapshot', None), patch.object(reader, '_loaded_at', None),
            patch.object(reader, '_surfaces', {}), patch.object(reader, 'monotonic', return_value=100),
            patch.object(reader, '_now', return_value=self.snap.captured_at + timedelta(minutes=1)),
            patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}),
        ):
            context.start()
            self.addCleanup(context.stop)

    def prepare(self, **changes):
        state = tuple(changes.get(name, getattr(self, name)) for name in
                      ('source', 'devices', 'observed', 'approved', 'differences', 'marker'))
        return reader.prepare_snapshot(self.snap, state, changes.get('now', reader._now()))

    def load(self, **changes):
        reader.CONFIG_PATH.write_text('{"enabled":true}', encoding='utf-8-sig')
        with patch.object(reader, 'fetch_snapshot', return_value=self.prepare(**changes)):
            self.assertTrue(reader.refresh())

    def project(self, payload=None, approved=None, surface='admin_logins'):
        values = sources()
        return reader.project_payload(values[0] if payload is None else payload,
                                      baseline=values[1] if approved is None else approved, audit_surface=surface)

    def test_disabled_reader_never_fetches_or_writes_status(self):
        with patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertFalse(reader.refresh())
            self.assertEqual(self.project(), tuple(sources()[:2]))
        fetch.assert_not_called()
        self.assertFalse(reader.STATUS_PATH.exists())

    def test_strict_flags_and_context_guard_before_config_source_or_sql(self):
        for value in ('true', '{"enabled":1}', '{"enabled":"true"}', '{"enabled":false}'):
            reader.CONFIG_PATH.write_text(value)
            self.assertFalse(reader.enabled())
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(reader, 'read_current_snapshot') as read, \
                    patch.object(operational_postgres, 'connect_collector') as connect:
                with self.assertRaises(reader.AdminReadError):
                    reader.fetch_snapshot()
                read.assert_not_called()
                connect.assert_not_called()

    def test_preparation_compares_content_not_only_counts_and_marker(self):
        self.assertEqual(self.prepare(), self.snap.catalog)
        approved = deepcopy(self.approved)
        approved[0] = (approved[0][0], 'OTHER_PRIVATE', True)
        for changes in ({'approved': approved}, {'differences': []}, {'devices': self.devices[:-1]},
                        {'observed': self.observed[:-1]}, {'marker': None},
                        {'marker': (self.marker[0], '0' * 64, self.marker[2])}):
            with self.assertRaises(reader.AdminReadError):
                self.prepare(**changes)

    def test_retained_sql_accounts_and_dates_are_not_added_to_current_payload_or_baseline(self):
        observed = [*self.observed, ('__fortimanager__', 'OLD_PRIVATE', 'cache_sem_confirmacao_atual', True)]
        devices = deepcopy(self.devices)
        position = next(i for i, row in enumerate(devices) if row[0] == '__fortimanager__')
        row = list(devices[position])
        row[-2] = self.snap.catalog.published_at - timedelta(days=1)
        devices[position] = tuple(row)
        self.load(observed=observed, devices=devices)
        projected = self.project()
        self.assertEqual(projected, tuple(sources()[:2]))
        self.assertNotIn('OLD_PRIVATE', json.dumps(projected))
        self.assertIsNone(reader._snapshot.devices[-1][-1])

    def test_marker_future_expiry_and_naive_clocks_are_blocked(self):
        for marker in ((reader._now() + timedelta(seconds=1), *self.marker[1:]),
                       (self.marker[0] - timedelta(seconds=reader.SYNC_TTL_SECONDS), *self.marker[1:]),
                       (self.marker[0].replace(tzinfo=None), *self.marker[1:])):
            with self.assertRaises(reader.AdminReadError):
                self.prepare(marker=marker)

    def test_exact_projection_keeps_optional_fields_order_dates_totals_and_input_unchanged(self):
        self.load()
        payload = sources()[0]
        payload['total_ok'] = 99
        original = deepcopy(payload)
        with patch.object(reader, 'fetch_snapshot') as fetch, patch.object(reader, 'read_current_snapshot') as read:
            actual, approved = self.project(payload)
        self.assertEqual(actual, payload)
        self.assertEqual(payload, original)
        self.assertEqual(approved, sources()[1])
        self.assertNotIn('consulta_valida', actual['dispositivos']['__fortimanager__'])
        fetch.assert_not_called()
        read.assert_not_called()
        counts = reader.read_audit_snapshot()['por_superficie']['admin_logins']['fontes']
        self.assertEqual(counts, {'postgresql': 1, 'cache_local': 0})

    def test_different_or_partial_cache_and_changed_flags_stay_local(self):
        self.load()
        for field, value in (('admins', ['OTHER_PRIVATE']), ('consulta_valida', False), ('removidos', ['OTHER_PRIVATE'])):
            payload = sources()[0]
            payload['dispositivos']['FGT_TEST'][field] = value
            self.assertEqual(self.project(payload)[0], payload)
        for delta in (-1, 1):
            payload = sources()[0]
            payload['atualizado_em'] = (self.snap.catalog.published_at + timedelta(minutes=delta)).isoformat()
            self.assertEqual(self.project(payload)[0], payload)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['admin_logins']['fontes']['postgresql'], 0)

    def test_approval_edit_wins_over_old_sql_and_never_gets_reverted(self):
        self.load()
        approved = sources()[1]
        approved['FGT_TEST'].append('NEW_APPROVAL_PRIVATE')
        self.assertEqual(self.project(approved=approved), (sources()[0], approved))
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['admin_logins']['fallbacks_por_motivo'],
                         {'baseline_divergente': 1})

    def test_malformed_duplicate_accounts_do_not_get_silently_deduplicated(self):
        self.load()
        for payload in ({}, {'dispositivos': []}, sources()[0]):
            if payload.get('dispositivos'):
                payload['dispositivos']['FGT_TEST']['admins'] *= 2
            self.assertEqual(self.project(payload)[0], payload)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['admin_logins']['fontes']['postgresql'], 0)

    def test_expired_negative_age_and_disabled_memory_fall_back(self):
        self.load()
        for clock in (99, 111):
            with patch.object(reader, 'monotonic', return_value=clock):
                self.assertIsNone(reader._catalog())
        reader.CONFIG_PATH.write_text('{"enabled":false}')
        self.assertIsNone(reader._catalog())

    def test_fetch_reads_only_existing_native_files_and_read_only_sql_without_activating(self):
        state = (self.source, self.devices, self.observed, self.approved, self.differences, self.marker)
        with patch.object(reader, 'read_current_snapshot', return_value=self.snap) as read, \
                patch.object(reader, 'read_rows', return_value=state), \
                patch.object(operational_postgres, 'connect_collector') as connect:
            self.assertEqual(reader.fetch_snapshot(), self.snap.catalog)
            read.assert_called_once_with()
            connect.assert_called_once_with(read_only=True)
        self.assertIsNone(reader._snapshot)

    def test_refresh_clears_old_memory_and_status_never_exports_accounts_or_driver_errors(self):
        self.load()
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('SECRET_PRIVATE_DRIVER')):
            self.assertFalse(reader.refresh())
        self.assertIsNone(reader._snapshot)
        status = reader.STATUS_PATH.read_text()
        self.assertNotIn('PRIVATE', status)
        self.assertIn('falha_na_leitura', status)

    def test_default_audit_never_accesses_sql_and_explicit_check_never_activates(self):
        with patch.object(reader, 'fetch_snapshot', return_value=self.prepare()) as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
            fetch.assert_not_called()
            self.assertEqual(audit.main(['--check-database']), 0)
            fetch.assert_called_once_with()
            self.assertNotIn('PRIVATE', output.getvalue())
        self.assertIsNone(reader._snapshot)

    def test_telemetry_whitelist_rejects_identity_keys_and_private_reasons(self):
        self.load()
        self.project()
        reader._publish_status('leitura_preparada', None)
        with patch.object(audit, 'datetime') as clock:
            clock.now.return_value = reader._now()
            clock.fromisoformat.side_effect = __import__('datetime').datetime.fromisoformat
            self.assertTrue(audit._observed_status()['leitor_preparado'])
            value = json.loads(reader.STATUS_PATH.read_text())
            value['leituras_observadas']['por_superficie']['ACCOUNT_PRIVATE'] = {}
            reader.STATUS_PATH.write_text(json.dumps(value))
            with self.assertRaises(ValueError):
                audit._observed_status()

    def test_worker_is_optional_guarded_and_singleton(self):
        with patch.object(reader, '_worker', None), patch.object(reader.threading, 'Thread') as thread:
            with patch.object(reader, 'allowed_runtime', return_value=False):
                self.assertIsNone(reader.start_reader())
                thread.assert_not_called()
            reader.start_reader()
            thread.return_value.start.assert_called_once_with()
            self.assertIs(reader.start_reader(), thread.return_value)
            self.assertEqual(thread.call_count, 1)


if __name__ == '__main__':
    unittest.main()
