"""Native RF preparation is opt-in, scoped, memory-only and measurement-conservative."""

from copy import deepcopy
from datetime import timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_ap_radio_reader as audit
from services import ap_radio_reader as reader
from services import operational_postgres
from tests.unit import operational_ap_radio_sync_test as fixtures


class ApRadioReaderTest(unittest.TestCase):
    def setUp(self):
        self.catalog = fixtures.build()
        self.state = fixtures.state(self.catalog, marker=True)
        self.destination = {'destino_compativel': True}
        self.native = fixtures.payload()
        self.now = fixtures.NOW + timedelta(minutes=2)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.config = Path(temporary.name) / 'read.json'
        for context in (
            patch.object(reader, 'CONFIG_PATH', self.config),
            patch.object(reader, 'STATUS_PATH', self.config.parent / 'status.json'),
            patch.object(reader, '_surfaces', {}),
            patch.object(reader, '_snapshot', None), patch.object(reader, '_loaded_at', None),
            patch.object(reader, '_now', return_value=self.now), patch.object(reader, 'monotonic', return_value=100),
            patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}),
        ):
            context.start()
            self.addCleanup(context.stop)

    def prepare(self, **changes):
        return reader.prepare_snapshot(changes.get('catalog', self.catalog), changes.get('state', self.state),
                                       changes.get('destination', self.destination), changes.get('now', self.now))

    def enable(self):
        self.config.write_text('{"enabled":true}', encoding='utf-8-sig')

    def load(self):
        self.enable()
        with patch.object(reader, 'fetch_snapshot', return_value=self.prepare()):
            self.assertTrue(reader.refresh())

    def lookup(self, record=None, **changes):
        return reader.lookup(self.native['aps'][0] if record is None else record,
                             controller=changes.get('controller', self.native['controller']),
                             site=changes.get('site', self.native['aps'][0]['site_id']))

    def test_default_is_disabled_and_lookup_without_snapshot_does_no_file_or_sql_access(self):
        self.assertFalse(reader.enabled())
        with patch.object(reader, 'enabled') as enabled, patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertIsNone(self.lookup())
        enabled.assert_not_called()
        fetch.assert_not_called()
        self.assertFalse(list(self.config.parent.iterdir()))

    def test_flag_requires_real_boolean_and_authorized_production_context(self):
        for value in ('true', '{"enabled":1}', '{"enabled":"true"}', '{"enabled":false}'):
            self.config.write_text(value)
            self.assertFalse(reader.enabled())
        self.enable()
        self.assertTrue(reader.enabled())
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml'), ('RIGEL', 'invalid')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}):
                self.assertFalse(reader.enabled())

    def test_snapshot_matches_content_without_requiring_fresh_query_capture_to_equal_stored_marker(self):
        fresh = fixtures.build(minutes=1)
        snapshot = self.prepare(catalog=fresh)
        self.assertEqual(len(snapshot['aps']), 1)
        self.assertEqual(snapshot['sincronizado_em'], self.state[1][0].isoformat())
        offset = timezone(timedelta(hours=-3))
        initial, marker, rows = self.state
        marker = (marker[0].astimezone(offset), *marker[1:])
        self.assertEqual(self.prepare(state=(initial, marker, rows)), snapshot)

    def test_unrelated_source_file_or_global_publication_changes_do_not_replace_native_rf_receipts(self):
        source = fixtures.payload()
        source['aps'][0]['nome'] = 'RENAMED_ONLY'
        source['timestamp'] = '2026-11-19T14:01:00'
        fresh = fixtures.build(source, minutes=1)
        self.assertNotEqual(fresh.payload['sha256_arquivo_origem'], self.catalog.payload['sha256_arquivo_origem'])
        self.assertEqual(fresh.payload['sha256_projecao'], self.catalog.payload['sha256_projecao'])
        self.assertEqual(self.prepare(catalog=fresh), self.prepare())

    def test_unknown_measurement_and_missing_metrics_are_not_replaced_with_receipt_or_zero(self):
        self.load()
        result = self.lookup()
        self.assertIsNone(result['medido_em'])
        self.assertFalse(result['data_medicao_confirmada'])
        self.assertNotEqual(result['recebido_em'], result['medido_em'])
        stats = result['estatisticas']['registros'][0]
        self.assertIsNone(stats['tx_retry'])
        self.assertEqual(stats['situacao_campos']['tx_retry'], 'ausente')
        self.assertEqual(stats['cu_total'], 0)
        self.assertEqual(stats['situacao_campos']['cu_total'], 'informado')
        self.assertNotIn('SECRET', repr(result))

    def test_tables_are_kept_separate_without_joining_by_band_channel_or_position(self):
        self.load()
        result = self.lookup()
        self.assertEqual(len(result['configuracoes']['registros']), 2)
        self.assertEqual(len(result['estatisticas']['registros']), 1)
        self.assertEqual(result, self.catalog.payload['aps'][0])
        result['configuracoes']['registros'].clear()
        self.assertEqual(len(self.lookup()['configuracoes']['registros']), 2)

    def test_lookup_requires_mac_site_controller_and_same_native_receipt_not_name_ip_or_legacy_projection(self):
        self.load()
        original = self.native['aps'][0]
        for changes in ({'mac': None}, {'mac': '00:11:22:33:44:66'}, {'site_id': 'OTHER'},
                        {'coletado_em': self.now.isoformat()}, {'radios_nativos': None},
                        {'em_manutencao': True}, {'ativo': False}, {'status': 'maintenance'}):
            self.assertIsNone(self.lookup({**original, **changes}))
        self.assertIsNone(self.lookup(controller={'ip': '192.0.2.99', 'porta': 8443}))
        self.assertIsNone(self.lookup(site='OTHER'))
        with patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertIsNotNone(self.lookup({**original, 'nome': 'OTHER', 'ip': '192.0.2.99'}))
        fetch.assert_not_called()

    def test_metric_states_channels_and_measurement_claims_are_validated_before_lookup(self):
        self.load()
        for kind in ('zero_for_absent', 'bool_for_zero', 'channel_type', 'measured', 'future'):
            record = deepcopy(self.native['aps'][0])
            native = record['radios_nativos']
            if kind == 'zero_for_absent':
                native['estatisticas']['registros'][0]['tx_retry'] = 0
            elif kind == 'bool_for_zero':
                native['estatisticas']['registros'][0]['cu_total'] = False
            elif kind == 'channel_type':
                native['configuracoes']['registros'][0]['canal'] = False
            elif kind == 'measured':
                native['medido_em'] = self.now.isoformat()
                native['data_medicao_confirmada'] = True
            else:
                native['recebido_em'] = (self.now + timedelta(minutes=1)).isoformat()
            self.assertIsNone(self.lookup(record), kind)

    def test_disabled_or_expired_or_clock_regressed_snapshot_is_not_used(self):
        self.load()
        for clock in (111, 99):
            with patch.object(reader, 'monotonic', return_value=clock):
                self.assertIsNone(self.lookup())
        self.config.write_text('{"enabled":false}')
        self.assertIsNone(self.lookup())

    def test_absent_historical_rows_are_not_adopted_and_duplicate_or_nonboolean_flags_are_rejected(self):
        state = deepcopy(self.state)
        for table in fixtures.module.RF_TABLES:
            old = list(state[2][table][0])
            old[2] = '00:11:22:33:44:66'
            old[-1] = False
            state[2][table] = (*state[2][table], tuple(old))
        self.assertEqual(len(self.prepare(state=state)['aps']), 1)
        state[2][fixtures.module.RF_TABLES[0]] += (state[2][fixtures.module.RF_TABLES[0]][0],)
        with self.assertRaises(reader.RadioReadError):
            self.prepare(state=state)
        state = deepcopy(self.state)
        row = state[2][fixtures.module.RF_TABLES[0]][0]
        state[2][fixtures.module.RF_TABLES[0]] = ((*row[:-1], 1),)
        with self.assertRaises(reader.RadioReadError):
            self.prepare(state=state)

    def test_mismatched_table_content_and_bool_numeric_equivalence_are_rejected(self):
        for value in (99, False):
            state = deepcopy(self.state)
            table = fixtures.module.RF_TABLES[2]
            row = list(state[2][table][0])
            row[8] = value
            state[2][table] = (tuple(row),)
            with self.assertRaises(reader.RadioReadError):
                self.prepare(state=state)

    def test_newer_local_receipt_is_diagnosed_but_never_adopted(self):
        newer = fixtures.build(fixtures.updated(), minutes=1)
        with self.assertRaises(reader.RadioReadError) as error:
            self.prepare(catalog=newer)
        self.assertEqual(error.exception.code, 'coleta_local_posterior_ao_sql')
        self.assertIsNone(reader._snapshot)

    def test_newer_sql_receipt_is_distinct_from_content_conflict(self):
        newer = fixtures.build(fixtures.updated(), minutes=1)
        with self.assertRaises(reader.RadioReadError) as error:
            self.prepare(state=fixtures.state(newer, marker=True))
        self.assertEqual(error.exception.code, 'coleta_local_anterior_ao_sql')

    def test_different_metrics_at_identical_receipt_are_still_a_conflict(self):
        state = deepcopy(self.state)
        table = fixtures.module.RF_TABLES[2]
        row = list(state[2][table][0])
        row[8] = 99
        state[2][table] = (tuple(row),)
        with self.assertRaises(reader.RadioReadError) as error:
            self.prepare(state=state)
        self.assertEqual(error.exception.code, 'conflito_no_mesmo_recebimento')

    def test_changed_identity_set_is_not_explained_away_as_a_new_cycle(self):
        state = deepcopy(self.state)
        for table in fixtures.module.RF_TABLES:
            row = list(state[2][table][0])
            row[2] = '00:11:22:33:44:66'
            state[2][table] = (tuple(row),)
        with self.assertRaises(reader.RadioReadError) as error:
            self.prepare(state=state)
        self.assertEqual(error.exception.code, 'conteudo_divergente')

    def test_mixed_receipt_directions_do_not_hide_a_conflict_on_another_ap(self):
        source = fixtures.payload()
        second = deepcopy(source['aps'][0])
        second['mac'] = '00:11:22:33:44:66'
        second['radios_nativos']['mac'] = second['mac']
        source['aps'].append(second)
        catalog = fixtures.build(source)
        state = fixtures.state(catalog, marker=True)
        table = fixtures.module.RF_TABLES[0]
        rows = [list(row) for row in state[2][table]]
        rows[0][4] -= timedelta(seconds=10)
        rows[1][4] += timedelta(seconds=10)
        state[2][table] = tuple(tuple(row) for row in rows)
        with self.assertRaises(reader.RadioReadError) as error:
            self.prepare(catalog=catalog, state=state)
        self.assertEqual(error.exception.code, 'coletas_nao_alinhadas')
        rows[1][4] = catalog.rows[table][1][4]
        state[2][table] = tuple(tuple(row) for row in rows)
        stats = fixtures.module.RF_TABLES[2]
        values = [list(row) for row in state[2][stats]]
        values[1][8] = 99
        state[2][stats] = tuple(tuple(row) for row in values)
        with self.assertRaises(reader.RadioReadError) as error:
            self.prepare(catalog=catalog, state=state)
        self.assertEqual(error.exception.code, 'conflito_no_mesmo_recebimento')

    def test_invalid_or_future_sql_receipt_is_not_accepted_as_another_cycle(self):
        for stamp in (self.now + timedelta(seconds=1), self.now.replace(tzinfo=None), None):
            state = deepcopy(self.state)
            table = fixtures.module.RF_TABLES[0]
            row = list(state[2][table][0])
            row[4] = stamp
            state[2][table] = (tuple(row),)
            with self.assertRaises(reader.RadioReadError) as error:
                self.prepare(state=state)
            self.assertEqual(error.exception.code, 'data_invalida')

    def test_timing_diagnostic_is_exported_safely_and_failure_still_clears_snapshot(self):
        self.load()
        newer = fixtures.build(fixtures.updated(), minutes=1)
        with patch.object(reader, 'fetch_snapshot', side_effect=lambda: self.prepare(catalog=newer)):
            self.assertFalse(reader.refresh())
            with patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(audit.main(['--check-database']), 1)
        self.assertIsNone(reader._snapshot)
        self.assertIsNone(reader._loaded_at)
        self.assertEqual(json.loads(reader.STATUS_PATH.read_text())['diagnostico'],
                         'coleta_local_posterior_ao_sql')
        self.assertEqual(json.loads(output.getvalue())['diagnostico'], 'coleta_local_posterior_ao_sql')
        for sensitive in ('PRIVATE', 'SECRET', '00:11:22:33:44:55', '192.0.2.1'):
            self.assertNotIn(sensitive, output.getvalue())

    def test_missing_tampered_future_or_incompatible_marker_and_parent_binding_are_rejected(self):
        initial, marker, rows = self.state
        for bad in (None, (*marker[:-1], 99), (self.now + timedelta(seconds=1), *marker[1:]),
                    (*marker[:4], '0' * 64, *marker[5:])):
            with self.assertRaises(reader.RadioReadError):
                self.prepare(state=(initial, bad, rows))
        with self.assertRaises(reader.RadioReadError):
            self.prepare(destination={'destino_compativel': False})
        with self.assertRaises(reader.RadioReadError):
            self.prepare(now=fixtures.NOW - timedelta(seconds=1))

    def test_fetch_is_readonly_and_authorized_before_source_and_database_access(self):
        conn, cursor = MagicMock(), MagicMock()
        conn.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchone.side_effect = [('sentinel', 'sentinel_collector', 5433), self.state[0], self.state[1],
                                       ('192.0.2.1', 8443)]
        cursor.fetchall.side_effect = [*self.state[2].values(), [('PRIVATE_SITE',)],
                                       [('00:11:22:33:44:55', 'PRIVATE_SITE')]]
        with patch.object(reader, 'read_confirmed_catalog', return_value=self.catalog), \
                patch.object(operational_postgres, 'connect_collector') as connect:
            connect.return_value.__enter__.return_value = conn
            self.assertEqual(len(reader.fetch_snapshot()['aps']), 1)
        connect.assert_called_once_with(read_only=True)
        self.assertTrue(all(call.args[0].startswith(('SET ', 'SELECT ')) for call in cursor.execute.call_args_list))
        self.assertIsNone(reader._snapshot)
        with patch.dict(os.environ, {'SENTINEL_RUNTIME_MODE': 'hml'}), \
                patch.object(reader, 'read_confirmed_catalog') as read, \
                patch.object(operational_postgres, 'connect_collector') as connect:
            with self.assertRaises(reader.RadioReadError):
                reader.fetch_snapshot()
        read.assert_not_called()
        connect.assert_not_called()

    def test_failed_refresh_or_disable_discards_memory_and_publishes_only_status(self):
        self.load()
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('SECRET')):
            self.assertFalse(reader.refresh())
        self.assertIsNone(reader._snapshot)
        with patch.object(reader, 'enabled', side_effect=[True, False]), \
                patch.object(reader, 'fetch_snapshot', return_value=self.prepare()):
            self.assertFalse(reader.refresh())
        self.assertIsNone(reader._snapshot)
        self.config.write_text('{"enabled":false}')
        with patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertFalse(reader.refresh())
        fetch.assert_not_called()
        self.assertEqual({path.name for path in self.config.parent.iterdir()}, {'read.json', 'status.json'})
        self.assertEqual(json.loads(reader.STATUS_PATH.read_text())['modo'], 'desabilitado')

    def test_default_audit_has_no_sql_and_explicit_check_never_activates_reader_or_exports_identifiers(self):
        with patch.object(reader, 'fetch_snapshot') as fetch, patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        self.assertTrue(json.loads(output.getvalue())['worker_instalado'])
        with patch.object(reader, 'fetch_snapshot', return_value=self.prepare()), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main(['--check-database']), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result['sem_data_de_medicao'], 1)
        self.assertEqual(result['metricas_por_situacao']['tx_retry'], {'ausente': 1})
        self.assertFalse(result['integracao_telas_ativada'])
        for sensitive in ('PRIVATE', 'SECRET', '00:11:22:33:44:55', '192.0.2.1'):
            self.assertNotIn(sensitive, output.getvalue())
        self.assertFalse(self.config.exists())

    def test_errors_are_whitelisted_and_do_not_leak_exceptions_or_start_other_services(self):
        with patch.object(reader, 'read_confirmed_catalog', side_effect=RuntimeError('SECRET')):
            with self.assertRaises(reader.RadioReadError) as error:
                reader.fetch_snapshot()
        self.assertNotIn('SECRET', str(error.exception))
        with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('SECRET')), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main(['--check-database']), 1)
        self.assertNotIn('SECRET', output.getvalue())


if __name__ == '__main__':
    unittest.main()
