from copy import deepcopy
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
from time import monotonic
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_fortimanager_vpn_reader as audit
from scripts.database.capture_fortimanager_vpns import encode
from scripts.database.import_fortimanager_vpns import build_catalog
from services import fortimanager_vpn_reader as reader
from tests.unit.fortimanager_vpn_import_test import payload


class FortiManagerVPNReaderTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.catalog = build_catalog(encode(payload()))
        self.rows = self.catalog.rows['vpns_fortimanager']
        self.now = self.rows[0][-1] + timedelta(seconds=10)
        self.marker = (len(self.rows), self.rows[0][10], self.catalog.payload['sha256_projecao'])
        for context in (
            patch.object(reader, 'CONFIG_PATH', root / 'config.json'),
            patch.object(reader, 'STATUS_PATH', root / 'status.json'),
            patch.object(reader, '_snapshot', {}), patch.object(reader, '_loaded_at', None),
            patch.object(reader, '_read_counts', {'postgresql': 0, 'cache_local': 0}),
            patch.object(reader, '_surface_reads', {}),
            patch.object(reader, '_last_projection', None),
            patch.object(reader, '_now', return_value=self.now),
            patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}),
        ):
            context.start()
            self.addCleanup(context.stop)
        self.snapshot = reader.prepare_snapshot(self.rows, ['REG_A'], self.marker, self.now)
        self.record = deepcopy(next(iter(self.snapshot.values())))

    def enable(self):
        reader.CONFIG_PATH.write_text('{"enabled":true}', encoding='utf-8')

    def load(self):
        self.enable()
        with patch.object(reader, 'fetch_snapshot', return_value=self.snapshot):
            self.assertTrue(reader.refresh())

    def test_default_lookup_has_no_io(self):
        with patch.object(reader, 'enabled') as flag, patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertIsNone(reader.lookup(self.record))
            self.assertEqual(reader.project(self.record), self.record)
            flag.assert_not_called()
            fetch.assert_not_called()

    def test_disabled_invalid_hml_or_other_machine_does_not_access_sql(self):
        cases = [('RIGEL', 'production', '{}'), ('RIGEL', 'production', '{"enabled":"true"}'),
                 ('RIGEL', 'production', 'bad'), ('RIGEL', 'production', '[]'),
                 ('OTHER', 'production', '{"enabled":true}'), ('RIGEL', 'hml', '{"enabled":true}')]
        for machine, mode, config in cases:
            reader.CONFIG_PATH.write_text(config, encoding='utf-8')
            with patch.dict(os.environ, {'COMPUTERNAME': machine, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(reader, 'fetch_snapshot') as fetch:
                self.assertFalse(reader.refresh())
                fetch.assert_not_called()

    def test_snapshot_preserves_unbound_identity_without_inventing_serial(self):
        self.assertEqual(len(self.snapshot), 2)
        self.assertEqual({item['regional'] for item in self.snapshot.values()}, {'REG_A', 'SEM_REGIONAL'})
        for item in self.snapshot.values():
            self.assertNotIn('firewall_serial', item)
            self.assertNotIn('password', item)
            self.assertEqual(item['vpn_source'], 'fortimanager_proxy')

    def test_invalid_evidence_context_binding_and_count_reject_whole_snapshot(self):
        cases = [((), ['REG_A'], self.marker), (self.rows, ['REG_A'], None),
                 (self.rows, ['REG_A'], (99, self.marker[1], self.marker[2])),
                 (self.rows, ['REG_A'], (2, self.marker[1], '0' * 64)),
                 (self.rows, ['REG_B'], self.marker), (self.rows + self.rows, ['REG_A'], self.marker)]
        for index, value in [(0, 'ssh'), (3, 'other-vdom'), (5, None), (7, 'ausente'),
                             (10, self.now + timedelta(seconds=5)), (14, self.now + timedelta(seconds=5))]:
            changed = list(self.rows[0])
            changed[index] = value
            cases.append(((tuple(changed), self.rows[1]), ['REG_A'], self.marker))
        for rows, codes, marker in cases:
            with self.subTest(rows=len(rows)), self.assertRaises(ValueError):
                reader.prepare_snapshot(rows, codes, marker, self.now)

    def test_naive_timestamp_is_rejected(self):
        changed = list(self.rows[0])
        changed[10] = changed[10].replace(tzinfo=None)
        with self.assertRaises(ValueError):
            reader.prepare_snapshot([tuple(changed), self.rows[1]], ['REG_A'], self.marker, self.now)

    def test_fetch_uses_read_only_transaction_and_one_consistent_snapshot(self):
        with patch('services.operational_postgres.connect_collector') as connect, \
                patch('services.operational_postgres._identity'):
            cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = self.marker
            cursor.fetchall.side_effect = [self.rows, [('REG_A',)]]
            self.assertEqual(reader.fetch_snapshot(), self.snapshot)
            connect.assert_called_once_with(read_only=True)
            statements = [call.args[0] for call in cursor.execute.call_args_list]
            self.assertEqual(statements[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            self.assertTrue(all(sql.startswith(('SET ', 'SELECT ')) for sql in statements))
            self.assertTrue(any('presente_na_captura' in sql for sql in statements))

    def test_refresh_publishes_after_transaction_and_without_identifiers(self):
        self.enable()
        events = []
        with patch('services.operational_postgres.connect_collector') as connect, \
                patch('services.operational_postgres._identity'), \
                patch.object(reader, '_publish_status', side_effect=lambda *_: events.append('status')):
            cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = self.marker
            cursor.fetchall.side_effect = [self.rows, [('REG_A',)]]
            connect.return_value.__exit__.side_effect = lambda *_: events.append('finished')
            self.assertTrue(reader.refresh())
        self.assertEqual(events, ['finished', 'status'])
        reader._publish_status('prepared', 2)
        status = reader.STATUS_PATH.read_text(encoding='utf-8')
        self.assertNotIn('PRIVATE', status)
        self.assertTrue(json.loads(status)['integracao_telas_ativada'])
        self.assertEqual(json.loads(status)['superficies_preparadas'],
                         ['vpns', 'detalhe_regional', 'regionais', 'notificacoes',
                          'mapa', 'fluxo_neural', 'exportacao_fluxo_neural'])

    def test_lookup_is_exact_never_sql_and_returns_a_copy(self):
        self.load()
        with patch.object(reader, 'fetch_snapshot') as fetch:
            for field in reader.IDENTITY_FIELDS:
                self.assertIsNone(reader.lookup(dict(self.record, **{field: 'different'})))
            self.assertIsNone(reader.lookup(dict(self.record, vpn_source='fortigate_ssh')))
            self.assertIsNone(reader.lookup(dict(self.record, vdom_origem='resposta_equipamento')))
            found = reader.lookup(self.record)
            found['status'] = 'corrupted'
            self.assertNotEqual(reader.lookup(self.record)['status'], 'corrupted')
            fetch.assert_not_called()

    def test_disabling_or_stale_memory_keeps_local(self):
        self.load()
        with patch.object(reader, '_loaded_at', monotonic() - 11):
            self.assertIsNone(reader.lookup(self.record))
        reader.CONFIG_PATH.write_text('{"enabled":false}', encoding='utf-8')
        self.assertIsNone(reader.lookup(self.record))
        self.assertFalse(reader.refresh())
        self.assertEqual(reader._snapshot, {})
        self.assertEqual(json.loads(reader.STATUS_PATH.read_text())['modo'], 'desabilitado')

    def test_failed_refresh_clears_memory_without_leaking_exception(self):
        self.load()
        logger = MagicMock()
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('PRIVATE-PASSWORD')):
            self.assertFalse(reader.refresh(logger))
        self.assertIsNone(reader.lookup(self.record))
        self.assertNotIn('PRIVATE-PASSWORD', str(logger.warning.call_args_list))
        self.assertNotIn('PRIVATE-PASSWORD', reader.STATUS_PATH.read_text())

    def test_disable_during_refresh_discards_result(self):
        with patch.object(reader, 'enabled', side_effect=[True, False]), \
                patch.object(reader, 'fetch_snapshot', return_value=self.snapshot):
            self.assertFalse(reader.refresh())
        self.assertEqual(reader._snapshot, {})

    def test_local_newer_or_same_time_conflict_wins(self):
        self.load()
        changed = 'offline' if self.record['status'] == 'online' else 'online'
        for local in [dict(self.record, status=changed),
                      dict(self.record, coletado_em=self.now.isoformat(), status=changed),
                      dict(self.record, interface='local-change')]:
            self.assertEqual(reader.project(local), local)

    def test_old_local_can_use_newer_sql_without_replacing_metadata(self):
        self.load()
        local = dict(self.record, coletado_em=(self.rows[0][10] - timedelta(seconds=30)).isoformat(),
                     status='offline', comentario='local-metadata', nome='local-name')
        original = deepcopy(local)
        result = reader.project(local)
        self.assertEqual(result['status'], self.record['status'])
        self.assertEqual(result['comentario'], 'local-metadata')
        self.assertEqual(result['nome'], 'local-name')
        self.assertEqual(local, original)

    def test_protected_status_missing_time_or_different_binding_stays_local(self):
        self.load()
        for local in [dict(self.record, ativo=False), dict(self.record, em_manutencao=True),
                      dict(self.record, status='maintenance'), dict(self.record, coletado_em=None),
                      dict(self.record, regional='REG_B')]:
            self.assertEqual(reader.project(local), local)

    def test_no_invented_observation_ttl_or_legacy_date_conversion(self):
        self.load()
        # Cache freshness remains the caller's existing policy; a fresh SQL read is not a new collection.
        self.assertEqual(reader.project(self.record)['coletado_em'], self.record['coletado_em'])
        self.assertEqual(reader.project(self.record)['ultima_verificacao'], self.record['ultima_verificacao'])

    def test_default_audit_does_not_query_or_modify_files(self):
        with patch.object(reader, 'fetch_snapshot') as fetch, patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
            fetch.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertFalse(result['postgresql_acessado'])
        self.assertFalse(result['arquivos_modificados'])
        self.assertFalse(result['integracao_telas_ativada'])

    def test_explicit_audit_sanitizes_output_and_preserves_disabled_flag(self):
        with patch.object(reader, 'fetch_snapshot', return_value=self.snapshot), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main(['--check-database']), 0)
        self.assertNotIn('PRIVATE', output.getvalue())
        result = json.loads(output.getvalue())
        self.assertEqual(result['vpns'], 2)
        self.assertTrue(result['publicacao_sql_confere'])
        self.assertFalse(reader.CONFIG_PATH.exists())
        self.assertFalse(reader.STATUS_PATH.exists())

    def test_audit_refuses_hml_and_does_not_leak_database_errors(self):
        with patch.dict(os.environ, {'SENTINEL_RUNTIME_MODE': 'hml'}), \
                patch.object(reader, 'fetch_snapshot') as fetch, patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(audit.main(['--check-database']), 1)
            fetch.assert_not_called()
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('PRIVATE-PASSWORD')), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main(['--check-database']), 1)
        self.assertNotIn('PRIVATE-PASSWORD', output.getvalue())

    def test_reader_start_is_singleton_without_starting_any_collector(self):
        existing = MagicMock()
        existing.is_alive.return_value = True
        with patch.object(reader, '_worker', existing):
            self.assertIs(reader.start_reader(), existing)
        with patch.object(reader, '_worker', None), patch.object(reader.threading, 'Thread') as thread:
            reader.start_reader()
            self.assertTrue(thread.call_args.kwargs['daemon'])
            thread.return_value.start.assert_called_once_with()

    def test_hml_and_other_machine_cannot_start_reader(self):
        for machine, mode in [('OTHER', 'production'), ('RIGEL', 'hml')]:
            with patch.dict(os.environ, {'COMPUTERNAME': machine, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(reader.threading, 'Thread') as thread:
                self.assertIsNone(reader.start_reader())
                thread.assert_not_called()


if __name__ == '__main__':
    unittest.main()
